// Dedicated Module: Check (Col Z) Status
// Connected to index.html

window.CheckZModule = (() => {
  function getCheckBoxesData() {
      return Object.values(boxesMap).filter(b => b.isCheckBox).map(b => {
        const rec = savedQc[b.series];
        const isOk = rec && rec.qcState === 'OK';
        return {
          boxNo: b.boxNo,
          series: b.series,
          title: b.title,
          author: b.author,
          isbn: b.expectedIsbn,
          qty: `${rec ? rec.scannedQty : 0}/${b.caseQty}`,
          location: b.location,
          status: isOk ? 'OK' : 'PENDING'
        };
      });
    }

  function renderCheckStatusPage() {
      const list = getCheckBoxesData();
      const ok = list.filter(x => x.status === 'OK').length;
      document.getElementById('whP3CheckCount').textContent = list.length;
      document.getElementById('whP3OkCount').textContent = ok;
      document.getElementById('whP3PendingCount').textContent = list.length - ok;
  
      document.getElementById('whCheckBoxesList').innerHTML = list.length
        ? list.map(x => `
            <div class="wh-card wh-between" style="border-color:${x.status === 'OK' ? '#10b981' : '#f59e0b'};">
              <div>
                <strong>Box No: ${x.boxNo}</strong> <span style="color:#94a3b8;">(Series: ${x.series})</span>
                <div style="font-size:0.82rem; margin-top:2px;">${x.title} • <span style="color:#7dd3fc;">${x.author}</span></div>
                <div style="font-size:0.76rem; color:#94a3b8; font-family:monospace;">ISBN/FNSKU: ${x.isbn} • Qty: ${x.qty} • Loc: ${x.location}</div>
              </div>
              <div class="wh-row">
                <span class="wh-pill" style="color:${x.status === 'OK' ? '#34d399' : '#fb7185'};">${x.status}</span>
                <button type="button" class="wh-btn wh-btn-blue" onclick="WhOps.switchMainModule('box_qc'); WhOps.selectChip('${x.series}')">Open QC →</button>
              </div>
            </div>
          `).join('')
        : `<div class="wh-card" style="text-align:center; color:#94a3b8;">Koi Col Z "Check" box nahi mila.</div>`;
    }

  function exportCheckStatusExcel() {
      const list = getCheckBoxesData();
      if (!list.length) return alert('Koi Check box nahi hai.');
      const wb = XLSX.utils.book_new();
      XLSX.utils.book_append_sheet(wb, XLSX.utils.json_to_sheet(list), 'Check_Col_Z');
      XLSX.writeFile(wb, `Check_Boxes_ColZ_${new Date().toISOString().slice(0, 10)}.xlsx`);
    }

  return { getCheckBoxesData, renderCheckStatusPage, exportCheckStatusExcel };
})();
