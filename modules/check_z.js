// modules/check_z.js
window.CheckZModule = (() => {
  const flagged = [];
  function addFlaggedItem() {
    const box = (document.getElementById('checkZBoxInput')?.value || '').trim();
    const note = (document.getElementById('checkZNoteInput')?.value || 'Col Z Check').trim();
    if (!box) return;
    flagged.unshift({ box, note, time: new Date().toLocaleTimeString() });
    const bEl = document.getElementById('checkZBoxInput');
    if (bEl) bEl.value = '';
    renderFlagged();
  }
  function renderFlagged() {
    const body = document.getElementById('checkZTableBody');
    if (!body) return;
    body.innerHTML = flagged.length ? flagged.map((f, i) => `
      <tr><td>${i + 1}</td><td>${f.box}</td><td>${f.note}</td><td>${f.time}</td></tr>
    `).join('') : '<tr><td colspan="4" style="text-align:center;color:#94a3b8;">No flagged boxes yet.</td></tr>';
  }
  function exportCheckZExcel() {
    if (!flagged.length) return alert('No flagged items to export.');
    const ws = XLSX.utils.json_to_sheet(flagged);
    const wb = XLSX.utils.book_new();
    XLSX.utils.book_append_sheet(wb, ws, 'Check_Col_Z');
    XLSX.writeFile(wb, `Check_Col_Z_${new Date().toISOString().slice(0, 10)}.xlsx`);
  }
  return { addFlaggedItem, renderFlagged, exportCheckZExcel };
})();
