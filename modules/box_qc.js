// modules/box_qc.js
window.BoxQcModule = (() => {
  const qcItems = [];
  let lastScanCode = '';
  let lastScanTs = 0;

  function beepAlert() {
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      const ctx = new Ctx();
      const osc = ctx.createOscillator();
      osc.type = 'sine';
      osc.frequency.value = 880;
      osc.connect(ctx.destination);
      osc.start();
      setTimeout(() => osc.stop(), 120);
    } catch (_) {}
  }

  function addQcScan() {
    const boxId = (document.getElementById('qcBoxIdInput')?.value || 'BOX-1').trim() || 'BOX-1';
    const itemCode = (document.getElementById('qcItemInput')?.value || '').trim();
    if (!itemCode) return;
    const now = Date.now();
    if (itemCode === lastScanCode && (now - lastScanTs) < 1500) {
      return alert('Same label scanned within 1.5s cooldown.');
    }
    lastScanCode = itemCode;
    lastScanTs = now;
    beepAlert();
    qcItems.unshift({ boxId, itemCode, result: 'VERIFIED', time: new Date().toLocaleTimeString() });
    const el = document.getElementById('qcItemInput');
    if (el) el.value = '';
    renderQc();
  }

  function renderQc() {
    const body = document.getElementById('qcTableBody');
    if (!body) return;
    body.innerHTML = qcItems.length ? qcItems.map((q, i) => `
      <tr><td>${i + 1}</td><td>${q.boxId}</td><td>${q.itemCode}</td><td>${q.result}</td><td>${q.time}</td></tr>
    `).join('') : '<tr><td colspan="5" style="text-align:center;color:#94a3b8;">No QC items scanned yet.</td></tr>';
  }

  function exportQcExcel() {
    if (!qcItems.length) return alert('No QC rows to export.');
    const ws = XLSX.utils.json_to_sheet(qcItems);
    const wb = XLSX.utils.book_new();
    XLSX.utils.book_append_sheet(wb, ws, 'Box_QC');
    XLSX.writeFile(wb, `Box_QC_${new Date().toISOString().slice(0, 10)}.xlsx`);
  }

  return { addQcScan, renderQc, exportQcExcel };
})();
