// Dedicated Module: Book Extractor & USPS Tracking
// Connected to index.html

pdfjsLib.GlobalWorkerOptions.workerSrc = 'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.worker.min.js';

    const STORAGE_RULES_KEY = 'book_extractor_format_rules_v8';
    const STORAGE_RECORDS_KEY = 'book_extractor_records_backup_v4';
    const STORAGE_COLS_KEY = 'book_extractor_column_layout_v7';
    const STORAGE_PAGE_KEY = 'book_extractor_active_page_v11';

    const DEFAULT_COLUMNS = [
      { key: 'source', label: 'Source', enabled: true },
      { key: 'isbn', label: 'ISBN', enabled: true },
      { key: 'title', label: 'Title', enabled: true },
      { key: 'author', label: 'Author', enabled: true },
      { key: 'binding', label: 'Binding', enabled: true },
      { key: 'publisher', label: 'Publisher', enabled: true },
      { key: 'weight', label: 'Weight', enabled: true },
      { key: 'pubDate', label: 'Publication Date', enabled: true },
      { key: 'currency', label: 'Currency', enabled: true },
      { key: 'price', label: 'Price', enabled: true },
      { key: 'salesRank', label: 'Sales Rank', enabled: true },
      { key: 'trackingId', label: 'Tracking ID', enabled: true },
      { key: 'status', label: 'Status', enabled: true },
      { key: 'deliveryDate', label: 'Delivery Date', enabled: true },
      { key: 'site', label: 'Extracted From Site', enabled: true }
    ];

    function switchStudioPage(pageKey) {
      const isIsbnLink = pageKey === 'isbn_link';
      const isUsps = pageKey === 'usps';
      const isPdfTa = !isIsbnLink && !isUsps;
      document.getElementById('page_isbn_link').classList.toggle('active', isIsbnLink);
      document.getElementById('page_pdf_ta').classList.toggle('active', isPdfTa);
      document.getElementById('page_usps').classList.toggle('active', isUsps);
      document.getElementById('tabIsbnLink').classList.toggle('active', isIsbnLink);
      document.getElementById('tabPdfTa').classList.toggle('active', isPdfTa);
      document.getElementById('tabUsps').classList.toggle('active', isUsps);
      try { localStorage.setItem(STORAGE_PAGE_KEY, pageKey); } catch (e) {}
    }

    function loadColumnLayout() {
      try {
        const raw = JSON.parse(localStorage.getItem(STORAGE_COLS_KEY) || 'null');
        if (Array.isArray(raw) && raw.length) {
          const mapByKey = new Map(raw.map(c => [c.key, c]));
          const merged = [];
          for (const item of raw) {
            const def = DEFAULT_COLUMNS.find(d => d.key === item.key);
            if (def) merged.push({ key: def.key, label: def.label, enabled: item.enabled !== false });
          }
          for (const def of DEFAULT_COLUMNS) {
            if (!mapByKey.has(def.key)) merged.push(Object.assign({}, def));
          }
          return merged;
        }
      } catch (e) {}
      return DEFAULT_COLUMNS.map(d => Object.assign({}, d));
    }

    let columnLayout = loadColumnLayout();
    let records = loadBackupRecords();
    let progressPollTimer = null;
    let taRows = [{ title: '', author: '' }, { title: '', author: '' }, { title: '', author: '' }];

    function saveColumnLayout() {
      try { localStorage.setItem(STORAGE_COLS_KEY, JSON.stringify(columnLayout)); } catch (e) {}
    }
    function getActiveColumns() {
      return columnLayout.filter(c => c.enabled);
    }
    function renderColumnManager() {
      const container = document.getElementById('columnManagerList');
      const activeCols = getActiveColumns();
      document.getElementById('activeColsBadge').textContent = activeCols.length + ' / ' + columnLayout.length + ' Columns Selected';
      let activeRank = 0;
      container.innerHTML = columnLayout.map((col, idx) => {
        if (col.enabled) activeRank++;
        const posLabel = col.enabled ? ('#' + activeRank) : 'OFF';
        return (
          '<div class="col-pill ' + (col.enabled ? '' : 'disabled-col') + '">' +
          '<span class="col-order-num">' + escapeHtml(posLabel) + '</span>' +
          '<label style="margin:0; display:inline-flex; align-items:center; gap:5px; cursor:pointer; color:var(--text);">' +
          '<input type="checkbox" ' + (col.enabled ? 'checked' : '') + ' onchange="toggleColumnEnabled(' + idx + ', this.checked)" />' +
          escapeHtml(col.label) +
          '</label>' +
          '<button class="col-move-btn" onclick="moveColumn(' + idx + ', -1)">←</button>' +
          '<button class="col-move-btn" onclick="moveColumn(' + idx + ', 1)">→</button>' +
          '</div>'
        );
      }).join('');
    }
    function toggleColumnEnabled(idx, isChecked) {
      if (!columnLayout[idx]) return;
      columnLayout[idx].enabled = Boolean(isChecked);
      saveColumnLayout();
      renderColumnManager();
      renderTable();
    }
    function moveColumn(idx, delta) {
      const target = idx + delta;
      if (target < 0 || target >= columnLayout.length) return;
      const tmp = columnLayout[idx];
      columnLayout[idx] = columnLayout[target];
      columnLayout[target] = tmp;
      saveColumnLayout();
      renderColumnManager();
      renderTable();
    }
    function selectAllColumns(enabled) {
      columnLayout.forEach(c => { c.enabled = Boolean(enabled); });
      saveColumnLayout();
      renderColumnManager();
      renderTable();
    }
    function resetColumnLayout() {
      columnLayout = DEFAULT_COLUMNS.map(d => Object.assign({}, d));
      saveColumnLayout();
      renderColumnManager();
      renderTable();
    }
    function placeSalesRankAtPosition(targetActivePos) {
      const rankIdx = columnLayout.findIndex(c => c.key === 'salesRank');
      if (rankIdx === -1) return;
      const [rankCol] = columnLayout.splice(rankIdx, 1);
      rankCol.enabled = true;
      const enabledItems = columnLayout.filter(c => c.enabled);
      const disabledItems = columnLayout.filter(c => !c.enabled);
      const clampedPos = Math.max(0, Math.min(enabledItems.length, targetActivePos - 1));
      enabledItems.splice(clampedPos, 0, rankCol);
      columnLayout = enabledItems.concat(disabledItems);
      saveColumnLayout();
      renderColumnManager();
      renderTable();
    }

    function syncAllSectionSites(siteVal) {
      if (!siteVal) return;
      document.getElementById('pdfSiteSelect').value = siteVal;
      document.getElementById('isbnSiteSelect').value = siteVal;
      document.getElementById('titleAuthorSiteSelect').value = siteVal;
      if (document.getElementById('linkSiteSelect').value !== 'auto') {
        document.getElementById('linkSiteSelect').value = siteVal;
      }
    }

    function escapeHtml(str) {
      return String(str || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
    }

    function log(msg, type = 'info') {
      const box = document.getElementById('logBox');
      const time = new Date().toLocaleTimeString();
      const color = type === 'err' ? '#f87171' : type === 'ok' ? '#4ade80' : type === 'warn' ? '#fbbf24' : '#38bdf8';
      box.innerHTML += '<div><span style="color:#64748b">[' + escapeHtml(time) + ']</span> <span style="color:' + color + '">' + escapeHtml(msg) + '</span></div>';
      box.scrollTop = box.scrollHeight;
    }

    function updateProgressBar(done, total, stageText, currentItemText, isRunning) {
      const safeTotal = Math.max(0, Number(total) || 0);
      const safeDone = Math.max(0, Math.min(safeTotal || Number(done) || 0, Number(done) || 0));
      const pct = safeTotal > 0 ? Math.round((safeDone / safeTotal) * 100) : (isRunning ? 15 : 0);
      const fill = document.getElementById('progressBarFill');
      fill.style.width = pct + '%';
      fill.classList.toggle('active', Boolean(isRunning));
      document.getElementById('progressPercentText').textContent = pct + '% (' + safeDone + ' / ' + safeTotal + ')';
      if (stageText) document.getElementById('progressStageText').textContent = stageText;
      if (currentItemText !== undefined && currentItemText !== null) {
        document.getElementById('progressCurrentItem').textContent = 'Current Item: ' + (currentItemText || 'None');
      }
      document.getElementById('progressRowsCounter').textContent = 'Rows Extracted: ' + records.length;
    }

    async function pollLiveProgressOnce() {
      const base = getServerBaseUrl();
      try {
        const res = await fetch(base + '/api/live-progress');
        if (!res.ok) return;
        const p = await res.json();
        if (p && p.running) {
          updateProgressBar(p.done || 0, p.total || 0, p.stage || 'Working...', p.current_item || 'Processing...', true);
          if (Array.isArray(p.new_rows) && p.new_rows.length) {
            appendUniqueRecords(p.new_rows);
          }
        }
      } catch (e) {}
    }

    function startProgressPolling() {
      stopProgressPolling();
      pollLiveProgressOnce();
      progressPollTimer = setInterval(pollLiveProgressOnce, 1200);
    }

    function stopProgressPolling() {
      if (progressPollTimer) {
        clearInterval(progressPollTimer);
        progressPollTimer = null;
      }
    }

    function loadBackupRecords() {
      try { return JSON.parse(localStorage.getItem(STORAGE_RECORDS_KEY) || '[]'); } catch (e) { return []; }
    }
    function saveBackupRecords() {
      try { localStorage.setItem(STORAGE_RECORDS_KEY, JSON.stringify(records)); } catch (e) {}
    }
    function getSourceLabel(r) {
      return (r.source || r.sourceInput || '').trim();
    }
    function getCellValue(r, key) {
      if (key === 'source') return getSourceLabel(r);
      if (['publisher', 'weight', 'currency', 'price'].includes(key)) return r[key] !== undefined && r[key] !== null ? String(r[key]) : '';
      return r[key] || '';
    }

    function appendUniqueRecords(newRows) {
      if (!Array.isArray(newRows) || !newRows.length) return 0;
      const existingKeys = new Set(
        records.map(r => (r.isbn || '').toUpperCase() + '|' + (r.title || '').toLowerCase() + '|' + (r.binding || '').toLowerCase() + '|' + (r.site || '').toLowerCase())
      );
      let added = 0;
      for (const r of newRows) {
        const normalized = Object.assign({}, r, { source: (r.source || r.sourceInput || '').trim(), publisher: r.publisher || '', weight: r.weight || '', currency: r.currency || '', price: r.price || '' });
        const key = (normalized.isbn || '').toUpperCase() + '|' + (normalized.title || '').toLowerCase() + '|' + (normalized.binding || '').toLowerCase() + '|' + (normalized.site || '').toLowerCase();
        if (!existingKeys.has(key)) {
          existingKeys.add(key);
          records.push(normalized);
          added++;
        }
      }
      saveBackupRecords();
      renderTable();
      document.getElementById('progressRowsCounter').textContent = 'Rows Extracted: ' + records.length;
      return added;
    }

    function getHelperSettings() {
      const browserChoice = document.getElementById('browserChoice').value;
      const maxPages = Math.max(1, Math.min(10, parseInt(document.getElementById('maxPagesPerLink').value || '3', 10)));
      return {
        browser_channel: browserChoice === 'edge' ? 'msedge' : 'chrome',
        max_pages: maxPages
      };
    }

    function getServerBaseUrl() {
      let raw = (document.getElementById('serverUrl').value || 'http://127.0.0.1:8000').trim();
      while (raw.endsWith('/')) raw = raw.slice(0, -1);
      return raw;
    }

    async function checkServer() {
      const base = getServerBaseUrl();
      const dot = document.getElementById('serverDot');
      const txt = document.getElementById('serverStatusText');
      const cpBadge = document.getElementById('checkpointBadge');
      try {
        const res = await fetch(base + '/health');
        if (res.ok) {
          dot.classList.add('online');
          txt.textContent = 'Local Helper Connected (Real Browser Ready)';
          try {
            const stRes = await fetch(base + '/api/checkpoint-status');
            if (stRes.ok) {
              const st = await stRes.json();
              cpBadge.textContent = st.exists
                ? 'Checkpoint Saved: ' + st.completed_count + ' items / ' + st.rows_count + ' rows'
                : 'Checkpoint: None';
            }
          } catch (e2) {}
          return true;
        }
      } catch (e) {}
      dot.classList.remove('online');
      txt.textContent = 'Local Helper Offline (Run run_server.bat)';
      return false;
    }

    function getSavedRules() {
      try { return JSON.parse(localStorage.getItem(STORAGE_RULES_KEY) || '[]'); } catch (e) { return []; }
    }
    function persistSavedRules(rules) {
      localStorage.setItem(STORAGE_RULES_KEY, JSON.stringify(rules));
      renderSavedRules();
    }
    function renderSavedRules() {
      const container = document.getElementById('savedRulesList');
      const rules = getSavedRules();
      if (!rules.length) {
        container.innerHTML = '<span style="font-size:0.78rem; color:#64748b;">No saved format rules yet.</span>';
        return;
      }
      container.innerHTML = rules.map((r, idx) => {
        const modeTag = r.spec && r.spec.pair_delimiter ? ('delim:' + r.spec.pair_delimiter) : 'rule';
        return (
          '<span class="rule-chip" title="' + escapeHtml(r.instruction || '') + '">' +
          '<span onclick="applySavedRuleToEditor(' + idx + ')" style="cursor:pointer;">' + escapeHtml(r.name) + '</span>' +
          '<span class="rule-mode">' + escapeHtml(modeTag) + '</span>' +
          ' <button onclick="deleteRule(' + idx + ')">×</button></span>'
        );
      }).join('');
    }
    function applySavedRuleToEditor(idx) {
      const rules = getSavedRules();
      if (rules[idx] && rules[idx].instruction) {
        document.getElementById('nlRuleInput').value = rules[idx].instruction;
      }
    }
    function deleteRule(idx) {
      const rules = getSavedRules();
      rules.splice(idx, 1);
      persistSavedRules(rules);
    }

    function buildLocalRuleSpec(instruction, fileName = '') {
      const lower = (instruction || '').toLowerCase();
      let pairDelimiter = 'auto';
      if (lower.includes('dash') || lower.includes(' - ') || lower.includes('-')) pairDelimiter = 'dash';
      else if (lower.includes('pipe') || lower.includes(' | ') || lower.includes('|')) pairDelimiter = 'pipe';
      else if (lower.includes('comma') || lower.includes(',')) pairDelimiter = 'comma';
      else if (lower.includes('by')) pairDelimiter = 'by';
      return {
        pair_delimiter: pairDelimiter,
        author_first: lower.includes('author first') || lower.includes('author - title') || lower.includes('author before title'),
        ignore_description: lower.includes('ignore') || lower.includes('discription') || lower.includes('description') || lower.includes('skip'),
        file_hint: (fileName || '').toLowerCase().replace(/\.pdf$/i, '').replace(/[^a-z0-9]+/g, ' ').trim(),
      };
    }

    function matchSavedRuleForFile(file, instruction) {
      const rules = getSavedRules();
      if (!rules.length) return null;
      const instrTrim = (instruction || '').trim().toLowerCase();
      if (instrTrim) {
        const byInstr = rules.find(r => (r.instruction || '').trim().toLowerCase() === instrTrim);
        if (byInstr) return byInstr;
      }
      if (file && file.name) {
        const cleanFile = file.name.toLowerCase().replace(/\.pdf$/i, '').replace(/[^a-z0-9]+/g, ' ').trim();
        const tokens = cleanFile.split(/\s+/).filter(t => t.length >= 3);
        const byName = rules.find(r => {
          const rName = (r.name || '').toLowerCase();
          const fHint = (r.spec && r.spec.file_hint) || '';
          return (cleanFile && rName.includes(cleanFile)) ||
                 (fHint && cleanFile.includes(fHint)) ||
                 tokens.some(tk => rName.includes(tk) || fHint.includes(tk));
        });
        if (byName) return byName;
      }
      return rules[rules.length - 1];
    }

    function syncPdfSiteToTitleAuthor(siteVal) {
      if (!siteVal) return;
      document.getElementById('titleAuthorSiteSelect').value = siteVal;
    }

    function isNoiseMetadataLine(line) {
      const l = (line || '').trim();
      if (!l || l.length < 2) return true;
      if (/^(?:page\s+\d+|sr\.?\s*no|s\.?\s*no|item\s*#|qty|quantity|rate|amount|total|subtotal|grand\s+total|gst|cgst|sgst|igst|tax|invoice|date|bill\s+to|ship\s+to|hsn|sac)\b/i.test(l)) return true;
      if (/^(?:rs\.?|inr|usd|\$|₹|€|£)\s*\d+/i.test(l)) return true;
      if (/^(?:publisher|publication\s+date|binding|format|weight|dimensions|language|pages|mrp|price|discount|edition|imprint)\s*[:\-]/i.test(l)) return true;
      if (/^\d+(?:\.\d+)?\s*(?:g|gm|gms|grams|kg|kgs|pages|pp)\b/i.test(l)) return true;
      return false;
    }

    function stripNoiseTokensFromTitle(text) {
      let t = (text || '').trim();
      t = t.replace(/^(?:title|book\s*name|book\s*title|name)\s*[:\-]\s*/i, '');
      t = t.replace(/\s+(?:rs\.?|inr|mrp|price|₹|\$)\s*[:\-]?\s*\d+(?:[.,]\d+)?.*$/i, '');
      t = t.replace(/\s*\(\s*(?:paperback|hardcover|kindle|edition|rs\.?[^)]*|₹[^)]*)\s*\)\s*$/i, '');
      return t.replace(/\s+/g, ' ').trim();
    }

    function cleanAuthorLabel(text) {
      let a = (text || '').trim();
      a = a.replace(/^(?:author|authors|written\s+by|by)\s*[:\-]?\s*/i, '');
      a = a.replace(/\s+(?:rs\.?|inr|mrp|price|₹|\$)\s*[:\-]?\s*\d+(?:[.,]\d+)?.*$/i, '');
      return a.replace(/\s+/g, ' ').trim();
    }

    async function extractColumnAwareLinesFromPdf(pdf, pageNum) {
      const page = await pdf.getPage(pageNum);
      const textContent = await page.getTextContent();
      const rawItems = [];

      for (const item of textContent.items) {
        const str = (item.str || '').trim();
        if (!str) continue;
        const x = item.transform[4];
        const y = item.transform[5];
        const w = item.width || (str.length * 5);
        const fontName = (item.fontName || '').toLowerCase();
        const isBold = fontName.includes('bold') || fontName.includes('black') || fontName.includes('heavy');
        rawItems.push({ str, x, y, endX: x + w, isBold });
      }

      if (!rawItems.length) return [];

      const yBands = new Map();
      for (const it of rawItems) {
        const yKey = Math.round(it.y / 4) * 4;
        if (!yBands.has(yKey)) yBands.set(yKey, []);
        yBands.get(yKey).push(it);
      }

      const sortedYs = Array.from(yBands.keys()).sort((a, b) => b - a);
      const columnChunks = [];

      for (const y of sortedYs) {
        const rowItems = yBands.get(y).sort((a, b) => a.x - b.x);
        let currentChunk = [rowItems[0]];
        for (let i = 1; i < rowItems.length; i++) {
          const prev = rowItems[i - 1];
          const curr = rowItems[i];
          const gap = curr.x - prev.endX;
          if (gap > 38) {
            columnChunks.push(currentChunk);
            currentChunk = [curr];
          } else {
            currentChunk.push(curr);
          }
        }
        columnChunks.push(currentChunk);
      }

      const structured = columnChunks.map(parts => {
        const startX = parts[0].x;
        const y = parts[0].y;
        const colBucket = Math.floor(startX / 220);
        return {
          colBucket,
          y,
          text: parts.map(p => p.str).join(' ').replace(/\s+/g, ' ').trim(),
          hasBold: parts.some(p => p.isBold)
        };
      });

      structured.sort((a, b) => (a.colBucket - b.colBucket) || (b.y - a.y));
      return structured;
    }

    async function ocrScannedPdfPage(pdf, pageNum, fileName) {
      const serverOnline = await checkServer();
      if (!serverOnline) {
        log('Scanned page ' + pageNum + ' in "' + fileName + '" detected, lekin Local Helper offline hai (OCR nahi chal saka).', 'err');
        return [];
      }
      try {
        const page = await pdf.getPage(pageNum);
        const viewport = page.getViewport({ scale: 2.0 });
        const canvas = document.createElement('canvas');
        canvas.width = viewport.width;
        canvas.height = viewport.height;
        const ctx = canvas.getContext('2d');
        await page.render({ canvasContext: ctx, viewport }).promise;
        const imgB64 = canvas.toDataURL('image/png');

        const lang = document.getElementById('ocrLangSelect').value || 'eng';
        const minConf = Math.max(20, Math.min(95, parseFloat(document.getElementById('ocrMinConf').value || '55')));

        const res = await fetch(getServerBaseUrl() + '/api/ocr-pdf-pages', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            pages: [{ page_num: pageNum, image_base64: imgB64 }],
            lang,
            min_confidence: minConf
          })
        });
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const data = await res.json();
        if (!data.ok) {
          log('OCR Error (' + fileName + '): ' + (data.error || 'Unknown OCR error'), 'err');
          return [];
        }
        const pRes = (data.pages && data.pages[0]) || null;
        if (!pRes) return [];
        if (pRes.low_confidence) {
          log(pRes.warning || ('Page ' + pageNum + ': Low OCR confidence — skipped to prevent wrong book search.'), 'warn');
          return [];
        }
        log('OCR Page ' + pageNum + ' ("' + fileName + '") succeeded with ' + pRes.confidence + '% confidence.', 'ok');
        return (pRes.text || '')
          .split(/\r?\n/)
          .map(t => ({ text: t.trim(), hasBold: false, colBucket: 0 }))
          .filter(x => x.text);
      } catch (e) {
        log('OCR Failed on Page ' + pageNum + ' ("' + fileName + '"): ' + e.message, 'err');
        return [];
      }
    }

    async function readSamplePagesText(file, maxSamplePages = 3) {
      const arrayBuffer = await file.arrayBuffer();
      const pdf = await pdfjsLib.getDocument({ data: arrayBuffer }).promise;
      const samples = [];
      const limit = Math.min(pdf.numPages, maxSamplePages);
      for (let p = 1; p <= limit; p++) {
        let lines = await extractColumnAwareLinesFromPdf(pdf, p);
        if (!lines.length) {
          lines = await ocrScannedPdfPage(pdf, p, file.name);
        }
        samples.push(lines.map(l => l.text).join('\n'));
      }
      return { pdf, samples };
    }

    async function analyzeAndSavePdfFormat(isManualSave = false) {
      const files = Array.from(document.getElementById('pdfFiles').files || []);
      const instruction = document.getElementById('nlRuleInput').value.trim();
      if (!files.length && !instruction) return alert('Upload a PDF or enter a format instruction first.');
      let spec = buildLocalRuleSpec(instruction, files[0] ? files[0].name : '');
      let defaultName = files[0] ? files[0].name.replace(/\.pdf$/i, '') : ('Format ' + (getSavedRules().length + 1));

      if (!isManualSave && files.length) {
        try {
          const serverOnline = await checkServer();
          const { samples } = await readSamplePagesText(files[0], 3);
          if (serverOnline) {
            updateProgressBar(0, 1, 'AI Reading PDF Format...', files[0].name, true);
            const res = await fetch(getServerBaseUrl() + '/api/analyze-pdf-format', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ sample_pages: samples, instruction, file_name: files[0].name })
            });
            if (res.ok) {
              const data = await res.json();
              if (data && data.rule) spec = Object.assign({}, spec, data.rule);
            }
          }
        } catch (e) {
          log('Format analysis error on "' + files[0].name + '": ' + e.message, 'err');
        } finally {
          updateProgressBar(1, 1, 'Format Read Complete', defaultName, false);
        }
      }

      const ruleName = prompt('Save PDF format rule name:', defaultName);
      if (!ruleName) return;
      const rules = getSavedRules();
      const entry = {
        name: ruleName.trim(),
        instruction: instruction || ('Auto-read format (' + spec.pair_delimiter + ')'),
        spec,
        updatedAt: Date.now()
      };
      const existingIdx = rules.findIndex(r => r.name.toLowerCase() === entry.name.toLowerCase());
      if (existingIdx >= 0) rules[existingIdx] = entry;
      else rules.push(entry);
      persistSavedRules(rules);
      log('Saved PDF format rule "' + entry.name + '".', 'ok');
    }

    function splitSingleTitleAuthorLine(line) {
      const cleanLine = (line || '').trim();
      if (!cleanLine) return { title: '', author: '' };
      if (cleanLine.includes('\t')) {
        const parts = cleanLine.split('\t');
        return { title: stripNoiseTokensFromTitle(parts[0]), author: cleanAuthorLabel(parts.slice(1).join(' ')) };
      }
      const bySplit = cleanLine.match(/^(.+?)\s+(?:by|BY|By)\s+(.+)$/);
      if (bySplit) return { title: stripNoiseTokensFromTitle(bySplit[1]), author: cleanAuthorLabel(bySplit[2]) };
      if (cleanLine.includes(' - ')) {
        const idx = cleanLine.lastIndexOf(' - ');
        return { title: stripNoiseTokensFromTitle(cleanLine.slice(0, idx)), author: cleanAuthorLabel(cleanLine.slice(idx + 3)) };
      }
      if (cleanLine.includes(' | ')) {
        const parts = cleanLine.split(' | ');
        return { title: stripNoiseTokensFromTitle(parts[0]), author: cleanAuthorLabel(parts.slice(1).join(' ')) };
      }
      if (cleanLine.includes(' — ')) {
        const idx = cleanLine.lastIndexOf(' — ');
        return { title: stripNoiseTokensFromTitle(cleanLine.slice(0, idx)), author: cleanAuthorLabel(cleanLine.slice(idx + 3)) };
      }
      if (cleanLine.includes(' – ')) {
        const idx = cleanLine.lastIndexOf(' – ');
        return { title: stripNoiseTokensFromTitle(cleanLine.slice(0, idx)), author: cleanAuthorLabel(cleanLine.slice(idx + 3)) };
      }
      if (cleanLine.includes(',')) {
        const idx = cleanLine.indexOf(',');
        const left = cleanLine.slice(0, idx).trim();
        const right = cleanLine.slice(idx + 1).trim();
        if (left && right && right.length <= 75) {
          return { title: stripNoiseTokensFromTitle(left), author: cleanAuthorLabel(right) };
        }
      }
      return { title: stripNoiseTokensFromTitle(cleanLine), author: '' };
    }

    function splitTitleAndAuthorBySpec(rawLine, spec) {
      let line = (rawLine || '').replace(/^(?:\d{1,3}[.)]\s*)/, '').trim();
      if (!line || isNoiseMetadataLine(line)) return null;

      const labeledBoth = line.match(/^(?:title|book\s*name)\s*[:\-]\s*(.+?)\s*(?:\||-|–|—|;)\s*(?:author|by)\s*[:\-]\s*(.+)$/i);
      if (labeledBoth) {
        return {
          title: stripNoiseTokensFromTitle(labeledBoth[1]),
          author: cleanAuthorLabel(labeledBoth[2])
        };
      }

      const delim = (spec && spec.pair_delimiter) || 'auto';
      const authorFirst = Boolean(spec && spec.author_first);
      let left = '', right = '', matched = false;

      if (delim === 'by' || (delim === 'auto' && /\s+(?:by|BY|By)\s+/.test(line))) {
        const m = line.match(/^(.+?)\s+(?:by|BY|By)\s+(.+)$/);
        if (m) { left = m[1].trim(); right = m[2].trim(); matched = true; }
      }
      if (!matched && (delim === 'dash' || (delim === 'auto' && /\s[-–—]\s/.test(line)))) {
        const m = line.match(/^(.+?)\s[-–—]\s(.+)$/);
        if (m) { left = m[1].trim(); right = m[2].trim(); matched = true; }
      }
      if (!matched && (delim === 'pipe' || (delim === 'auto' && line.includes('|')))) {
        const parts = line.split('|').map(s => s.trim()).filter(Boolean);
        if (parts.length >= 2) { left = parts[0]; right = parts.slice(1).join(' '); matched = true; }
      }
      if (!matched && (delim === 'comma' || (delim === 'auto' && line.includes(',')))) {
        const idx = line.indexOf(',');
        if (idx > 0) {
          const l = line.slice(0, idx).trim();
          const r = line.slice(idx + 1).trim();
          if (l && r && r.length <= 75) { left = l; right = r; matched = true; }
        }
      }
      if (!matched) return null;

      const tRaw = authorFirst ? right : left;
      const aRaw = authorFirst ? left : right;
      const tClean = stripNoiseTokensFromTitle(tRaw);
      const aClean = cleanAuthorLabel(aRaw);
      if (!tClean || isNoiseMetadataLine(tClean)) return null;
      return { title: tClean, author: aClean };
    }

    function extractCleanIsbnFromLine(line) {
      const m = (line || '').match(/(?:isbn(?:-1[03])?\s*[:#\-]?\s*)?((?:97[89][- ]?)?\d{9}[\dX])/i);
      if (!m) return '';
      const cleaned = m[1].replace(/[- ]/g, '').toUpperCase();
      return (cleaned.length === 10 || cleaned.length === 13) ? cleaned : '';
    }

    async function extractBooksFromPdfFile(file, instruction) {
      const matchedRule = matchSavedRuleForFile(file, instruction);
      const spec = matchedRule && matchedRule.spec
        ? Object.assign({}, buildLocalRuleSpec(instruction, file.name), matchedRule.spec)
        : buildLocalRuleSpec(instruction, file.name);

      let pdf;
      try {
        const arrayBuffer = await file.arrayBuffer();
        pdf = await pdfjsLib.getDocument({ data: arrayBuffer }).promise;
      } catch (err) {
        const msg = (err && err.name === 'PasswordException')
          ? 'Password-protected PDF hai ("' + file.name + '") — unlock karke upload karein.'
          : 'Corrupt ya invalid PDF ("' + file.name + '"): ' + ((err && err.message) || 'Cannot read file');
        log(msg, 'err');
        updateProgressBar(0, 1, 'PDF Read Error', file.name, false);
        return [];
      }

      const extracted = [];
      const seenExtracted = new Set();
      const sourceName = file.name;
      let currentBook = null;
      let totalLinesRead = 0;

      function flushCurrentBook() {
        if (!currentBook) return;
        const cleanT = stripNoiseTokensFromTitle(currentBook.title || '');
        const cleanA = cleanAuthorLabel(currentBook.author || '');
        const cleanI = (currentBook.isbn || '').trim();
        if (cleanT && !isNoiseMetadataLine(cleanT)) {
          const dedupKey = cleanT.toLowerCase() + '|' + cleanA.toLowerCase() + '|' + cleanI;
          if (!seenExtracted.has(dedupKey)) {
            seenExtracted.add(dedupKey);
            extracted.push(Object.assign({}, currentBook, { title: cleanT, author: cleanA, isbn: cleanI }));
          }
        }
        currentBook = null;
      }

      for (let p = 1; p <= pdf.numPages; p++) {
        updateProgressBar(p - 1, pdf.numPages, 'Reading PDF: ' + file.name, 'Page ' + p + ' of ' + pdf.numPages, true);
        let lines = await extractColumnAwareLinesFromPdf(pdf, p);

        if (!lines.length) {
          log('Page ' + p + ' of "' + file.name + '" has no selectable text — running local OCR...', 'info');
          lines = await ocrScannedPdfPage(pdf, p, file.name);
        }

        totalLinesRead += lines.length;

        for (let i = 0; i < lines.length; i++) {
          const line = (lines[i].text || '').trim();
          if (!line || line.length < 2) continue;

          const isbnFound = extractCleanIsbnFromLine(line);
          const labeledTitleMatch = line.match(/^(?:title|book\s*name|book\s*title)\s*[:\-]\s*(.+)$/i);
          const labeledAuthorMatch = line.match(/^(?:author|authors|written\s+by|by)\s*[:\-]\s*(.+)$/i);

          if (isbnFound && line.replace(/(?:isbn(?:-1[03])?\s*[:#\-]?\s*)/i, '').replace(/[- ]/g, '').toUpperCase() === isbnFound) {
            if (!currentBook) {
              currentBook = {
                source: sourceName, isbn: isbnFound, title: '', author: '',
                binding: '', publisher: '', weight: '', pubDate: '', currency: '', price: '', salesRank: '', site: 'PDF Local'
              };
            } else if (!currentBook.isbn) {
              currentBook.isbn = isbnFound;
            }
            continue;
          }

          if (isNoiseMetadataLine(line)) continue;

          if (labeledTitleMatch) {
            flushCurrentBook();
            const tPart = stripNoiseTokensFromTitle(labeledTitleMatch[1]);
            if (tPart && !isNoiseMetadataLine(tPart)) {
              currentBook = {
                source: sourceName, isbn: isbnFound || '', title: tPart, author: '',
                binding: '', publisher: '', weight: '', pubDate: '', currency: '', price: '', salesRank: '', site: 'PDF Local'
              };
            }
            continue;
          }

          if (labeledAuthorMatch) {
            const aPart = cleanAuthorLabel(labeledAuthorMatch[1]);
            if (currentBook && !currentBook.author && aPart) {
              currentBook.author = aPart;
              if (isbnFound && !currentBook.isbn) currentBook.isbn = isbnFound;
            }
            continue;
          }

          const pair = splitTitleAndAuthorBySpec(line, spec);
          if (pair && pair.title) {
            flushCurrentBook();
            currentBook = {
              source: sourceName, isbn: isbnFound || '', title: pair.title, author: pair.author || '',
              binding: '', publisher: '', weight: '', pubDate: '', currency: '', price: '', salesRank: '', site: 'PDF Local'
            };
            continue;
          }

          if (lines[i].hasBold && line.length >= 3 && line.length <= 130 && !isbnFound) {
            const cleanedBold = stripNoiseTokensFromTitle(line.replace(/^(?:\d{1,3}[.)]\s*)/, ''));
            if (cleanedBold && !isNoiseMetadataLine(cleanedBold)) {
              flushCurrentBook();
              currentBook = {
                source: sourceName, isbn: '', title: cleanedBold, author: '',
                binding: '', publisher: '', weight: '', pubDate: '', currency: '', price: '', salesRank: '', site: 'PDF Local'
              };
              continue;
            }
          }

          if (!spec.ignore_description && currentBook && !currentBook.author && line.length <= 65 && /^[A-Z][A-Za-z.'-]+(?:\s+[A-Z][A-Za-z.'-]+){1,4}$/.test(line)) {
            currentBook.author = cleanAuthorLabel(line);
            continue;
          }

          if (!currentBook && line.length >= 3 && line.length <= 115 && !isbnFound) {
            const cleanedLine = stripNoiseTokensFromTitle(line.replace(/^(?:\d{1,3}[.)]\s*)/, ''));
            if (cleanedLine && !isNoiseMetadataLine(cleanedLine)) {
              currentBook = {
                source: sourceName, isbn: '', title: cleanedLine, author: '',
                binding: '', publisher: '', weight: '', pubDate: '', currency: '', price: '', salesRank: '', site: 'PDF Local'
              };
            }
          }
        }
      }

      flushCurrentBook();

      if (totalLinesRead === 0) {
        log('Empty PDF ya unreadable scan ("' + file.name + '"): koi text extract nahi ho saka.', 'warn');
      }

      updateProgressBar(pdf.numPages, pdf.numPages, 'PDF Read Complete: ' + file.name, extracted.length + ' books found', false);
      log('Extracted ' + extracted.length + ' verified entries from "' + file.name + '".', extracted.length ? 'ok' : 'warn');
      return extracted;
    }

    function renderTitleAuthorGrid(focusCell = null) {
      const tbody = document.getElementById('titleAuthorGridBody');
      if (!tbody) return;
      if (!taRows.length) taRows = [{ title: '', author: '' }];
      tbody.innerHTML = taRows.map((row, idx) => (
        '<tr>' +
        '<td class="ta-idx-cell">' + (idx + 1) + '</td>' +
        '<td><input class="ta-cell" data-row="' + idx + '" data-col="title" type="text" value="' + escapeHtml(row.title) + '" placeholder="Book Title" oninput="onTaCellInput(this)" onkeydown="onTaCellKeyDown(event, ' + idx + ', \'title\')" /></td>' +
        '<td><input class="ta-cell" data-row="' + idx + '" data-col="author" type="text" value="' + escapeHtml(row.author) + '" placeholder="Author Name" oninput="onTaCellInput(this)" onkeydown="onTaCellKeyDown(event, ' + idx + ', \'author\')" /></td>' +
        '<td style="text-align:center;"><button type="button" class="ta-del-btn" onclick="removeTitleAuthorRow(' + idx + ')">×</button></td>' +
        '</tr>'
      )).join('');
      updateInputCounters();
      if (focusCell) {
        const target = tbody.querySelector('input[data-row="' + focusCell.row + '"][data-col="' + focusCell.col + '"]');
        if (target) target.focus();
      }
    }

    function onTaCellInput(el) {
      const rIdx = parseInt(el.getAttribute('data-row'), 10);
      const col = el.getAttribute('data-col');
      if (!Number.isNaN(rIdx) && taRows[rIdx]) {
        taRows[rIdx][col] = el.value;
        updateInputCounters();
      }
    }

    function onTaCellKeyDown(e, rIdx, col) {
      if (e.key === 'Enter') {
        e.preventDefault();
        if (col === 'title') renderTitleAuthorGrid({ row: rIdx, col: 'author' });
        else {
          const nextRow = rIdx + 1;
          if (nextRow >= taRows.length) taRows.push({ title: '', author: '' });
          renderTitleAuthorGrid({ row: nextRow, col: 'title' });
        }
      }
    }

    function addTitleAuthorRow(title = '', author = '', shouldFocus = false) {
      taRows.push({ title: (title || '').trim(), author: (author || '').trim() });
      renderTitleAuthorGrid(shouldFocus ? { row: taRows.length - 1, col: 'title' } : null);
    }
    function removeTitleAuthorRow(idx) {
      if (taRows.length <= 1) taRows = [{ title: '', author: '' }];
      else taRows.splice(idx, 1);
  
    function parseUspsTrackingNumbers() {
      const raw = document.getElementById('uspsTrackingInput').value || '';
      const tokens = raw
        .split(/[^A-Za-z0-9]+/)
        .map(s => s.replace(/[^A-Za-z0-9]/g, '').toUpperCase())
        .filter(s => s.length >= 8 && s.length <= 34);
      return Array.from(new Set(tokens));
    }

    function updateUspsTabEstimate() {
      const ids = parseUspsTrackingNumbers();
      const perTab = Math.max(1, Math.min(35, parseInt(document.getElementById('uspsBatchSize').value || '35', 10)));
      const tabsNeeded = ids.length > 0 ? Math.ceil(ids.length / perTab) : 0;
      document.getElementById('uspsCountBadge').textContent = ids.length + ' Tracking IDs';
      document.getElementById('uspsTabCalcBadge').textContent =
        ids.length + ' IDs -> ' + tabsNeeded + ' Tabs (' + perTab + '/tab)';
    }

    async function runUspsQueue(isResume = false) {
      updateUspsTabEstimate();
      const trackingNumbers = parseUspsTrackingNumbers();
      if (!trackingNumbers.length && !isResume) {
        return alert('Kripya kam se kam ek valid USPS tracking number daalein.');
      }
      if (!(await checkServer())) {
        return alert('Local Helper Offline. Pehle run_server.bat se server start karein.');
      }
      const batchSize = Math.max(1, Math.min(35, parseInt(document.getElementById('uspsBatchSize').value || '35', 10)));
      const maxOpenTabs = Math.max(1, Math.min(15, parseInt(document.getElementById('uspsMaxTabs').value || '8', 10)));
      const tabsEst = Math.ceil(trackingNumbers.length / batchSize);

      try {
        const data = await callHelperEndpoint(
          '/api/process-usps',
          {
            tracking_numbers: trackingNumbers,
            batch_size: batchSize,
            max_open_tabs: maxOpenTabs,
            resume: isResume
          },
          'USPS Tracking (' + trackingNumbers.length + ' IDs -> ' + tabsEst + ' tabs @ ' + batchSize + '/tab)'
        );
        const rows = (data.results || []).map(r => Object.assign({}, r, {
          isbn: r.isbn || r.trackingId || '',
          title: r.title || ('USPS ' + (r.trackingId || ''))
        }));
        const added = appendUniqueRecords(rows);
        await checkServer();
        updateProgressBar(
          trackingNumbers.length || 1,
          trackingNumbers.length || 1,
          'USPS Tracking Completed (' + (data.tabs_required || tabsEst) + ' tabs)',
          'Done',
          false
        );
        log('USPS Tracking added ' + added + ' rows across ' + (data.tabs_required || tabsEst) + ' tabs.', 'ok');
      } catch (e) {
        updateProgressBar(0, trackingNumbers.length || 1, 'USPS Tracking Error', e.message, false);
        log('USPS Tracking Error: ' + e.message, 'err');
      }
    }

    function exportUspsExcel() {
      const uspsRows = records.filter(r => r.trackingId || (r.source || '').toLowerCase().includes('usps'));
      if (!uspsRows.length) return alert('Export karne ke liye koi USPS tracking record nahi hai.');
      const formatted = uspsRows.map(r => ({
        'Source': getSourceLabel(r) || 'usps tracking',
        'Tracking ID': r.trackingId || r.isbn || '',
        'Status': r.status || '',
        'Delivery Date': r.deliveryDate || '',
        'Site': r.site || 'tools.usps.com'
      }));
      const ws = XLSX.utils.json_to_sheet(formatted);
      const wb = XLSX.utils.book_new();
      XLSX.utils.book_append_sheet(wb, ws, 'USPS_Tracking');
      const stamp = new Date().toISOString().slice(0, 10);
      XLSX.writeFile(wb, 'USPS_Tracking_' + stamp + '.xlsx');
      log('Exported ' + formatted.length + ' USPS rows to Excel.', 'ok');
    }

    updateUspsTabEstimate();
    renderTitleAuthorGrid();
    }
    function clearTitleAuthorRows() {
      taRows = [{ title: '', author: '' }, { title: '', author: '' }, { title: '', author: '' }];
      renderTitleAuthorGrid();
    }
    function handleTitleAuthorGridPaste(e) {
      const active = document.activeElement;
      if (!active || !active.classList || !active.classList.contains('ta-cell')) return;
      const clipText = (e.clipboardData || window.clipboardData)?.getData('text') || '';
      if (!clipText.includes('\n') && !clipText.includes('\t')) return;
      e.preventDefault();
      let startRow = parseInt(active.getAttribute('data-row'), 10) || 0;
      let startCol = active.getAttribute('data-col') === 'author' ? 1 : 0;
      const lines = clipText.split(/\r?\n/).filter(l => l.length > 0);
      for (let i = 0; i < lines.length; i++) {
        const targetRow = startRow + i;
        while (taRows.length <= targetRow) taRows.push({ title: '', author: '' });
        const line = lines[i];
        if (line.includes('\t')) {
          const cols = line.split('\t');
          if (startCol === 0) {
            taRows[targetRow].title = (cols[0] || '').trim();
            if (cols.length > 1) taRows[targetRow].author = cols.slice(1).join(' ').trim();
          } else {
            taRows[targetRow].author = cols.join(' ').trim();
          }
        } else {
          const parsed = splitSingleTitleAuthorLine(line);
          if (startCol === 0) {
            taRows[targetRow].title = parsed.title;
            if (parsed.author) taRows[targetRow].author = parsed.author;
          } else {
            taRows[targetRow].author = parsed.author || parsed.title;
          }
        }
      }
      renderTitleAuthorGrid({ row: Math.min(taRows.length - 1, startRow + lines.length - 1), col: 'title' });
      log('Pasted ' + lines.length + ' rows cleanly into Title & Author grid.', 'ok');
    }

    function appendExtractedToTitleAuthorBox(extractedRows) {
      if (!Array.isArray(extractedRows) || !extractedRows.length) return { addedCount: 0, newEntries: [] };
      const existingSet = new Set(
        taRows.filter(r => (r.title || '').trim()).map(r => (r.title || '').trim().toLowerCase() + '|' + (r.author || '').trim().toLowerCase())
      );
      let addedCount = 0;
      const newEntries = [];
      for (const r of extractedRows) {
        const t = (r.title || '').trim();
        const a = (r.author || '').trim();
        if (!t) continue;
        const key = t.toLowerCase() + '|' + a.toLowerCase();
        if (!existingSet.has(key)) {
          existingSet.add(key);
          const emptyIdx = taRows.findIndex(item => !(item.title || '').trim() && !(item.author || '').trim());
          if (emptyIdx >= 0) taRows[emptyIdx] = { title: t, author: a };
          else taRows.push({ title: t, author: a });
          addedCount++;
          newEntries.push({ title: t, author: a });
        }
      }
      renderTitleAuthorGrid();
      return { addedCount, newEntries };
    }

    function parseIsbns() {
      const raw = document.getElementById('isbnList').value || '';
      const tokens = raw.split(/[^0-9A-Za-z]+/).map(s => s.replace(/[^0-9Xx]/g, '').toUpperCase()).filter(s => s.length === 10 || s.length === 13);
      return Array.from(new Set(tokens));
    }
    function parseTitleAuthorEntries() {
      return taRows.filter(r => (r.title || '').trim()).map(r => ({ title: r.title.trim(), author: (r.author || '').trim() }));
    }
    function parseLinks() {
      const raw = document.getElementById('linkList').value || '';
      return raw.split(/\r?\n/).map(s => s.trim()).filter(s => s.startsWith('http://') || s.startsWith('https://'));
    }
    function updateInputCounters() {
      document.getElementById('isbnCountBadge').textContent = parseIsbns().length + ' ISBNs';
      document.getElementById('titleAuthorCountBadge').textContent = parseTitleAuthorEntries().length + ' Entries';
      document.getElementById('linkCountBadge').textContent = parseLinks().length + ' Links';
    }
    document.getElementById('isbnList').addEventListener('input', updateInputCounters);
    document.getElementById('linkList').addEventListener('input', updateInputCounters);

    async function callHelperEndpoint(endpoint, payload, stageLabel) {
      const base = getServerBaseUrl();
      const settings = getHelperSettings();
      const body = Object.assign({}, payload, settings);
      updateProgressBar(0, 1, stageLabel || 'Running helper task...', 'Connecting to browser...', true);
      startProgressPolling();
      try {
        const res = await fetch(base + endpoint, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body)
        });
        if (!res.ok) throw new Error((await res.text()) || ('HTTP ' + res.status));
        return await res.json();
      } finally {
        stopProgressPolling();
      }
    }

    async function runIsbnQueue(isResume = false) {
      updateInputCounters();
      const isbns = parseIsbns();
      if (!isbns.length && !isResume) return alert('Paste at least one ISBN.');
      const domain = document.getElementById('isbnSiteSelect').value || document.getElementById('amazonDomain').value;
      if (!(await checkServer())) return alert('Local Helper Offline. Run run_server.bat first.');
      try {
        const data = await callHelperEndpoint('/api/process-isbns', { isbns, domain, resume: isResume }, 'ISBN Working (' + domain + ')');
        const added = appendUniqueRecords(data.results || []);
        await checkServer();
        updateProgressBar(isbns.length || 1, isbns.length || 1, 'ISBN Working Completed (' + domain + ')', 'Done', false);
        log('ISBN Working (' + domain + ') added ' + added + ' rows.', 'ok');
      } catch (e) {
        updateProgressBar(0, isbns.length || 1, 'ISBN Working Error', e.message, false);
        log('ISBN Working Error: ' + e.message, 'err');
      }
    }

    async function runLinkQueue(isResume = false) {
      updateInputCounters();
      const links = parseLinks();
      if (!links.length && !isResume) return alert('Paste at least one link.');
      const linkSiteMode = document.getElementById('linkSiteSelect').value || 'amazon.in';
      const fallbackDomain = document.getElementById('amazonDomain').value;
      const domain = linkSiteMode === 'auto' ? fallbackDomain : linkSiteMode;
      if (!(await checkServer())) return alert('Local Helper Offline. Run run_server.bat first.');
      try {
        const data = await callHelperEndpoint('/api/process-links', { links, domain, site_mode: linkSiteMode, resume: isResume }, 'Link Working (' + domain + ')');
        const added = appendUniqueRecords(data.results || []);
        await checkServer();
        updateProgressBar(links.length || 1, links.length || 1, 'Link Working Completed (' + domain + ')', 'Done', false);
        log('Link Working (' + domain + ') added ' + added + ' rows.', 'ok');
      } catch (e) {
        updateProgressBar(0, links.length || 1, 'Link Working Error', e.message, false);
        log('Link Working Error: ' + e.message, 'err');
      }
    }

    async function runTitleAuthorQueue(isResume = false, overrideItems = null) {
      updateInputCounters();
      const items = Array.isArray(overrideItems) ? overrideItems : parseTitleAuthorEntries();
      if (!items.length && !isResume) return alert('Add at least one Title + Author row.');
      const domain = document.getElementById('titleAuthorSiteSelect').value || document.getElementById('amazonDomain').value;
      if (!(await checkServer())) {
        log('Local Helper Offline: Title + Author grid data preserved safely. Run run_server.bat and try again.', 'err');
        return alert('Local Helper Offline. Grid data safe hai — run_server.bat start karke dobara run karein.');
      }
      try {
        const data = await callHelperEndpoint('/api/process-title-author', { items, domain, resume: isResume }, 'Title + Author Working (' + domain + ')');
        const added = appendUniqueRecords(data.results || []);
        await checkServer();
        updateProgressBar(items.length || 1, items.length || 1, 'Title + Author Working Completed (' + domain + ')', 'Done', false);
        log('Title + Author Working (' + domain + ') added ' + added + ' binding rows.', 'ok');
      } catch (e) {
        updateProgressBar(0, items.length || 1, 'Title + Author Working Error', e.message, false);
        log('Title + Author Working Error (grid & previous rows preserved): ' + e.message, 'err');
      }
    }

    async function extractPdfOnlyToGrid() {
      const files = Array.from(document.getElementById('pdfFiles').files || []);
      if (!files.length) return alert('Select at least one PDF file.');
      const instruction = document.getElementById('nlRuleInput').value.trim();
      const pdfDomain = document.getElementById('pdfSiteSelect').value || document.getElementById('amazonDomain').value;
      syncPdfSiteToTitleAuthor(pdfDomain);

      let allPdfBooks = [];
      for (let i = 0; i < files.length; i++) {
        const rows = await extractBooksFromPdfFile(files[i], instruction);
        allPdfBooks.push(...rows);
      }
      const { addedCount } = appendExtractedToTitleAuthorBox(allPdfBooks);
      log('Added ' + addedCount + ' new Title + Author entries into grid (Site synced: ' + pdfDomain + ').', addedCount ? 'ok' : 'warn');
    }

    async function extractPdfToTitleAuthorAndRun(runNewOnly = true) {
      const files = Array.from(document.getElementById('pdfFiles').files || []);
      if (!files.length) return alert('Select at least one PDF file.');
      const instruction = document.getElementById('nlRuleInput').value.trim();
      const pdfDomain = document.getElementById('pdfSiteSelect').value || document.getElementById('amazonDomain').value;
      syncPdfSiteToTitleAuthor(pdfDomain);

      let allPdfBooks = [];
      for (let i = 0; i < files.length; i++) {
        const rows = await extractBooksFromPdfFile(files[i], instruction);
        allPdfBooks.push(...rows);
      }

      const { addedCount, newEntries } = appendExtractedToTitleAuthorBox(allPdfBooks);
      const batchToRun = runNewOnly
        ? (newEntries.length ? newEntries : allPdfBooks.map(b => ({ title: b.title, author: b.author || '' })).filter(x => x.title))
        : parseTitleAuthorEntries();

      if (!batchToRun.length) {
        log('PDF se koi valid Title/Author nahi mila (existing grid & table rows safe hain).', 'warn');
        return;
      }

      log('Syncing ' + batchToRun.length + ' verified entries to Title + Author Working on ' + pdfDomain + '...', 'info');
      await runTitleAuthorQueue(false, batchToRun);
    }

    function runActivePageResume() {
      const isIsbnLinkActive = document.getElementById('page_isbn_link').classList.contains('active');
      if (isIsbnLinkActive) {
        if (parseIsbns().length) runIsbnQueue(true);
        else runLinkQueue(true);
      } else {
        runTitleAuthorQueue(true);
      }
    }

    function handlePdfSelectionChange() {
      const files = Array.from(document.getElementById('pdfFiles').files || []);
      if (!files.length) return;
      const matched = matchSavedRuleForFile(files[0], document.getElementById('nlRuleInput').value.trim());
      if (matched) log('Matched saved rule "' + matched.name + '" for "' + files[0].name + '".', 'ok');
    }

    function renderTable() {
      const activeCols = getActiveColumns();
      document.getElementById('resultsHead').innerHTML = '<tr><th>#</th>' + activeCols.map(c => '<th>' + escapeHtml(c.label) + '</th>').join('') + '</tr>';
      const q = (document.getElementById('searchFilter').value || '').toLowerCase();
      const filtered = records.filter(r => !q || Object.values(r).some(v => String(v || '').toLowerCase().includes(q)));
      document.getElementById('rowCount').textContent = filtered.length;
      document.getElementById('resultsBody').innerHTML = filtered.map((r, i) => {
        const cells = activeCols.map(c => {
          const val = getCellValue(r, c.key);
          return '<td title="' + escapeHtml(val) + '">' + escapeHtml(val) + '</td>';
        }).join('');
        return '<tr><td>' + (i + 1) + '</td>' + cells + '</tr>';
      }).join('');
    }

    async function clearAllDataAndCheckpoint() {
      if (!confirm('Clear all extracted rows from table AND delete saved checkpoint on server?')) return;
      records = [];
      saveBackupRecords();
      renderTable();
      updateProgressBar(0, 0, 'Idle — Ready to start', 'None', false);
      try { await fetch(getServerBaseUrl() + '/api/reset-checkpoint', { method: 'POST' }); } catch (e) {}
      await checkServer();
      log('Cleared table and reset checkpoint.', 'warn');
    }

    function exportExcel() {
      if (!records.length) return alert('No rows to export yet.');
      const activeCols = getActiveColumns();
      if (!activeCols.length) return alert('Select at least one column before exporting.');
      const formatted = records.map(r => {
        const rowObj = {};
        for (const col of activeCols) rowObj[col.label] = getCellValue(r, col.key);
        return rowObj;
      });
      const ws = XLSX.utils.json_to_sheet(formatted);
      const wb = XLSX.utils.book_new();
      XLSX.utils.book_append_sheet(wb, ws, 'Books_Data');
      const stamp = new Date().toISOString().slice(0, 10);
      XLSX.writeFile(wb, 'Amazon_Books_Final_' + stamp + '.xlsx');
      log('Exported ' + formatted.length + ' rows to Excel.', 'ok');
    }

    const savedPage = localStorage.getItem(STORAGE_PAGE_KEY);
    if (savedPage === 'isbn_link' || savedPage === 'pdf_ta') {
      switchStudioPage(savedPage);
    }
    renderTitleAuthorGrid();
    renderColumnManager();
    renderSavedRules();
    updateInputCounters();
    renderTable();
    updateProgressBar(0, 0, 'Idle — Ready to start', 'None', false);
    checkServer();
