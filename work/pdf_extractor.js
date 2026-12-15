// Dedicated module file for Universal_Pdf_Data_Extractor inside WORK subheads.
// Commit this file in your GitHub repository as: work/pdf_extractor.js
window.renderWork_pdf_extractor = function(container) {
  container.innerHTML = `
    <div class="ui-card p-4 space-y-3 text-xs border-indigo-500/40">
      <div class="flex items-center justify-between gap-2 flex-wrap">
        <div>
          <div class="font-extrabold text-sm text-white">📄 Universal PDF Data Extractor (work/pdf_extractor.js)</div>
          <div class="text-[11px] text-slate-400 font-mono">Source Repo: sachin-01001/Universal_Pdf_Data_Extractor</div>
        </div>
        <a href="https://github.com/sachin-01001/Universal_Pdf_Data_Extractor" target="_blank" rel="noopener" class="px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-sky-300 font-bold border border-slate-700">
          GitHub Repo ↗
        </a>
      </div>
      <p class="text-slate-300 leading-relaxed">
        Yah module alag file <code class="font-mono text-emerald-300">work/pdf_extractor.js</code> se load ho raha hai. Yahan aap apne PDF extractor ka UI/parser code easily update aur debug kar sakte hain.
      </p>
      <div class="bg-slate-950/90 border border-slate-800 rounded-xl p-3 space-y-2">
        <label class="block text-[10px] font-bold uppercase text-amber-300">Paste PDF Text / Table Lines</label>
        <textarea id="pdfRawTextInput" rows="5" placeholder="PDF text yahan paste karein..." class="w-full inp-box p-2.5 text-xs font-mono"></textarea>
        <button type="button" onclick="extractPdfLinesAndIsbns()" class="btn-blue px-3.5 py-1.5 rounded-lg text-xs font-extrabold text-white">
          Extract ISBNs &amp; Lines
        </button>
        <pre id="pdfExtractedOutput" class="text-[11px] font-mono text-emerald-300 bg-slate-900/90 p-2.5 rounded-lg border border-slate-800 overflow-x-auto whitespace-pre-wrap">Extracted result yahan dikhega...</pre>
      </div>
    </div>
  `;
};
