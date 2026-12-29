/* ============================================================
   fine_list.js
   ============================================================ */

(function () {
  'use strict';

  /* ── Tab Toggle ── */
  const tabBtns = document.querySelectorAll('.tab-toggle__btn');
  const fineRows = document.querySelectorAll('.fine-row');

  tabBtns.forEach(btn => {
    btn.addEventListener('click', function () {
      tabBtns.forEach(b => b.classList.remove('tab-toggle__btn--active'));
      this.classList.add('tab-toggle__btn--active');

      const filter = this.dataset.filter;
      fineRows.forEach(row => {
        const status = row.dataset.fineStatus;
        row.style.display = (filter === 'all' || status === filter) ? '' : 'none';
      });
    });
  });

  /* ── Select All ── */
  const selectAll = document.getElementById('selectAll');
  const rowChecks = document.querySelectorAll('.row-check');
  const bulkBar   = document.getElementById('bulkActionsBar');
  const selCount  = document.getElementById('selectedCount');

  function updateBulk() {
    const n = [...rowChecks].filter(c => c.checked).length;
    if (bulkBar)  bulkBar.hidden  = n === 0;
    if (selCount) selCount.textContent = n;
  }

  if (selectAll) {
    selectAll.addEventListener('change', function () {
      const visible = [...rowChecks].filter(c => c.closest('tr').style.display !== 'none');
      visible.forEach(c => { c.checked = this.checked; c.closest('tr').classList.toggle('table-row--selected', this.checked); });
      updateBulk();
    });
  }

  rowChecks.forEach(cb => {
    cb.addEventListener('change', function () {
      this.closest('tr').classList.toggle('table-row--selected', this.checked);
      const all = [...rowChecks];
      if (selectAll) {
        selectAll.checked = all.every(c => c.checked);
        selectAll.indeterminate = all.some(c => c.checked) && !all.every(c => c.checked);
      }
      updateBulk();
    });
  });

  const bulkWaive = document.getElementById('bulkWaiveBtn');
  if (bulkWaive) {
    bulkWaive.addEventListener('click', function () {
      showToast('Use the Waive button on each fine row to waive a fine.', 'info');
    });
  }

  /* ── Waive individual fine (let native CSRF form POST handle it) ── */
  document.querySelectorAll('form .action-btn--waive').forEach(btn => {
    btn.closest('form')?.addEventListener('submit', function (e) {
      if (!confirm('Waive this fine? This action cannot be undone.')) {
        e.preventDefault();
      }
    });
  });

  /* ── Animate summary tiles ── */
  document.querySelectorAll('.fine-summary-tile').forEach((tile, i) => {
    tile.style.opacity = '0';
    tile.style.transform = 'translateY(16px)';
    tile.style.transition = `opacity .3s ease ${i * 70}ms, transform .3s ease ${i * 70}ms`;
    requestAnimationFrame(() => { tile.style.opacity = '1'; tile.style.transform = 'translateY(0)'; });
  });

  /* ── Sort headers ── */
  document.querySelectorAll('.th-sortable').forEach(th => {
    th.addEventListener('click', function () {
      const col = this.dataset.sort;
      const url = new URL(window.location.href);
      const cur = url.searchParams.get('sort');
      url.searchParams.set('sort', cur === col ? '-' + col : col);
      window.location.href = url.toString();
    });
  });

  /* ── Helpers ── */
  function showToast(msg, type = 'info') {
    const t = document.createElement('div');
    Object.assign(t.style, {
      position: 'fixed', bottom: '24px', right: '24px',
      padding: '12px 20px', borderRadius: '10px',
      fontFamily: "'DM Sans', sans-serif", fontSize: '13.5px', fontWeight: '500',
      color: '#fff',
      background: type === 'success' ? '#16a34a' : type === 'error' ? '#b91c1c' : '#2563eb',
      boxShadow: '0 8px 24px rgba(15,34,64,.2)',
      zIndex: '9999', opacity: '0', transform: 'translateY(12px)',
      transition: 'opacity .2s ease, transform .2s ease',
    });
    t.textContent = msg;
    document.body.appendChild(t);
    requestAnimationFrame(() => { t.style.opacity = '1'; t.style.transform = 'translateY(0)'; });
    setTimeout(() => { t.style.opacity = '0'; setTimeout(() => t.remove(), 250); }, 3500);
  }

})();
