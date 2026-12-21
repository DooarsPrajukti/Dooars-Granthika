/* ============================================================
   overdue_list.js
   ============================================================ */

(function () {
  'use strict';

  /* ── Dismiss Alert ── */
  const dismissAlert = document.getElementById('dismissAlert');
  const overdueAlert = document.querySelector('.overdue-alert');
  if (dismissAlert && overdueAlert) {
    dismissAlert.addEventListener('click', function () {
      overdueAlert.style.transition = 'opacity .2s ease, transform .2s ease, max-height .3s ease';
      overdueAlert.style.opacity = '0';
      overdueAlert.style.transform = 'translateY(-6px)';
      overdueAlert.style.maxHeight = overdueAlert.offsetHeight + 'px';
      requestAnimationFrame(() => {
        overdueAlert.style.maxHeight = '0';
        overdueAlert.style.marginBottom = '0';
        overdueAlert.style.paddingTop = '0';
        overdueAlert.style.paddingBottom = '0';
      });
      setTimeout(() => overdueAlert.remove(), 350);
    });
  }

  /* ── Select All ── */
  const selectAll = document.getElementById('selectAll');
  const rowChecks = document.querySelectorAll('.row-check');
  const bulkActionsBar = document.getElementById('bulkActionsBar');
  const selectedCount  = document.getElementById('selectedCount');

  function updateBulkBar() {
    const checked = [...rowChecks].filter(c => c.checked).length;
    if (bulkActionsBar) bulkActionsBar.hidden = checked === 0;
    if (selectedCount)  selectedCount.textContent = checked;
  }

  if (selectAll) {
    selectAll.addEventListener('change', function () {
      rowChecks.forEach(cb => {
        cb.checked = this.checked;
        cb.closest('tr').classList.toggle('table-row--selected', this.checked);
      });
      updateBulkBar();
    });
  }

  rowChecks.forEach(cb => {
    cb.addEventListener('change', function () {
      this.closest('tr').classList.toggle('table-row--selected', this.checked);
      const allChecked = [...rowChecks].every(c => c.checked);
      const anyChecked = [...rowChecks].some(c => c.checked);
      if (selectAll) {
        selectAll.checked = allChecked;
        selectAll.indeterminate = anyChecked && !allChecked;
      }
      updateBulkBar();
    });
  });

  /* ── Send Reminder (real endpoint: /members/<member_pk>/send-reminder/) ── */
  document.querySelectorAll('.action-btn--notify').forEach(btn => {
    btn.addEventListener('click', function () {
      const memberId = this.dataset.memberId || this.dataset.id;
      const member   = this.dataset.member || 'member';
      const orig     = this.innerHTML;
      const endpoint = this.dataset.url || (this.dataset.memberId ? `/members/${memberId}/send-reminder/` : null);
      if (!endpoint) {
        showToast('Reminder endpoint unavailable for this row.', 'error');
        return;
      }

      this.disabled = true;
      this.innerHTML = 'Sending…';

      fetch(endpoint, {
        method: 'POST',
        headers: { 'X-CSRFToken': getCsrf(), 'Accept': 'application/json' },
      })
      .then(r => r.json().then(data => ({ ok: r.ok, data })))
      .then(({ ok, data }) => {
        if (ok && data.success) {
          this.innerHTML = '✓ Sent';
          this.style.background = 'var(--success-bg)';
          this.style.color       = 'var(--success-text)';
          this.style.borderColor = 'var(--success-border)';
          showToast(data.message || `Reminder sent to ${member}`, 'success');
        } else {
          showToast(data.message || data.error || 'Failed to send reminder', 'error');
          this.innerHTML = orig;
        }
      })
      .catch(() => {
        showToast('Network error.', 'error');
        this.innerHTML = orig;
      })
      .finally(() => {
        setTimeout(() => {
          this.disabled = false;
          this.innerHTML = orig;
          this.style.background = '';
          this.style.color = '';
          this.style.borderColor = '';
        }, 3000);
      });
    });
  });

  /* ── Bulk Notify / Bulk Mark Lost (guide user cleanly instead of fake success toast) ── */
  const bulkNotifyBtn = document.getElementById('bulkNotifyBtn');
  if (bulkNotifyBtn) {
    bulkNotifyBtn.addEventListener('click', function () {
      showToast('Use the Notify button on each overdue row to send an email reminder.', 'info');
    });
  }

  const bulkMarkLostBtn = document.getElementById('bulkMarkLostBtn');
  if (bulkMarkLostBtn) {
    bulkMarkLostBtn.addEventListener('click', function () {
      showToast('Open the transaction detail or Missing Books page to mark a loan as lost.', 'info');
    });
  }

  /* ── Sort click ── */
  document.querySelectorAll('.th-sortable').forEach(th => {
    th.addEventListener('click', function () {
      const url = new URL(window.location.href);
      url.searchParams.set('sort', '-overdue_days');
      window.location.href = url.toString();
    });
  });

  /* ── Animate overdue bars ── */
  setTimeout(() => {
    document.querySelectorAll('.overdue-bar__fill').forEach(bar => {
      const target = bar.style.width;
      bar.style.width = '0%';
      requestAnimationFrame(() => {
        bar.style.transition = 'width .6s cubic-bezier(.4,0,.2,1)';
        bar.style.width = target;
      });
    });
  }, 100);

  /* ── Helpers ── */
  function getCsrf() {
    const m = document.querySelector('[name=csrfmiddlewaretoken]');
    return m ? m.value : '';
  }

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
