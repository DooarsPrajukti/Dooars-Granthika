/**
 * SAAS SUPERUSER DASHBOARD — admin.js
 * Handles: sidebar toggle, tabs, charts, toasts, filters, confirm dialogs
 */

/* ── Sidebar Toggle ─────────────────────────────────────── */
(function () {
  const sidebar = document.querySelector('.sidebar');
  const toggleBtn = document.getElementById('sidebar-toggle');
  const overlay = document.getElementById('sidebar-overlay');

  function setSidebarOpen(isOpen) {
    if (!sidebar) return;
    sidebar.classList.toggle('open', isOpen);
    if (overlay) overlay.classList.toggle('active', isOpen);
    if (toggleBtn) toggleBtn.setAttribute('aria-expanded', String(isOpen));
    document.body.style.overflow = (isOpen && window.innerWidth <= 1024) ? 'hidden' : '';
  }

  if (toggleBtn && sidebar) {
    toggleBtn.addEventListener('click', () => {
      setSidebarOpen(!sidebar.classList.contains('open'));
    });
  }

  if (overlay) {
    overlay.addEventListener('click', () => setSidebarOpen(false));
  }

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && sidebar && sidebar.classList.contains('open')) {
      setSidebarOpen(false);
    }
  });

  // Auto-close sidebar on nav item click (mobile)
  document.querySelectorAll('.nav-item').forEach(item => {
    item.addEventListener('click', () => {
      if (window.innerWidth <= 1024 && sidebar) {
        setSidebarOpen(false);
      }
    });
  });

  window.addEventListener('resize', () => {
    if (window.innerWidth > 1024 && sidebar?.classList.contains('open')) {
      setSidebarOpen(false);
    }
  });
})();

/* ── Active Nav Highlight ───────────────────────────────── */
document.addEventListener('DOMContentLoaded', () => {
  const notifMenu = document.querySelector('.notification-menu');
  const notifButton = document.getElementById('notif-btn');
  const notifPanel = document.getElementById('notif-panel');
  const notifItems = notifPanel?.querySelector('.notification-panel__items');
  const notifDot = notifButton?.querySelector('.dot');
  let notificationsLoaded = false;

  const loadNotifications = async () => {
    if (!notifMenu || !notifItems || notificationsLoaded) return;
    try {
      const response = await fetch(notifMenu.dataset.feedUrl, {
        credentials: 'same-origin',
        headers: { 'X-Requested-With': 'XMLHttpRequest' }
      });
      if (!response.ok) throw new Error('Notification request failed');
      const data = await response.json();
      notifItems.replaceChildren();
      if (notifDot) notifDot.hidden = !data.items.length;
      if (!data.items.length) {
        const empty = document.createElement('div');
        empty.className = 'notification-empty';
        empty.textContent = 'No new notifications.';
        notifItems.append(empty);
      } else {
        data.items.forEach(item => {
          const link = document.createElement('a');
          link.className = 'notification-item';
          link.href = item.url;
          const title = document.createElement('span');
          title.className = 'notification-item__title';
          title.textContent = item.title;
          const detail = document.createElement('span');
          detail.className = 'notification-item__detail';
          detail.textContent = item.detail;
          link.append(title, detail);
          notifItems.append(link);
        });
      }
      notificationsLoaded = true;
    } catch (_) {
      notifItems.replaceChildren();
      const error = document.createElement('div');
      error.className = 'notification-empty';
      error.textContent = 'Notifications could not be loaded. Please try again.';
      notifItems.append(error);
    }
  };

  if (notifButton && notifPanel) {
    notifButton.addEventListener('click', () => {
      const isOpen = !notifPanel.hidden;
      notifPanel.hidden = isOpen;
      notifButton.setAttribute('aria-expanded', String(!isOpen));
      if (!isOpen) loadNotifications();
    });
    document.addEventListener('click', event => {
      if (!notifMenu?.contains(event.target)) {
        notifPanel.hidden = true;
        notifButton.setAttribute('aria-expanded', 'false');
      }
    });
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape') {
        notifPanel.hidden = true;
        notifButton.setAttribute('aria-expanded', 'false');
      }
    });
  }

  const current = window.location.pathname;
  const links = [...document.querySelectorAll('.nav-item[href]')];

  // Find the best (longest) matching href for current path
  let bestMatch = null, bestLen = 0;
  links.forEach(link => {
    const href = link.getAttribute('href');
    if (current === href || (current.startsWith(href) && href !== '/superuser/')) {
      if (href.length > bestLen) { bestMatch = link; bestLen = href.length; }
    } else if (href === '/superuser/' && current === '/superuser/') {
      bestMatch = link; bestLen = href.length;
    }
  });
  if (bestMatch) bestMatch.classList.add('active');
});

/* ── Tab System ─────────────────────────────────────────── */
function initTabs(containerSelector = '.tabs') {
  document.querySelectorAll(containerSelector).forEach(tabsEl => {
    const buttons = tabsEl.querySelectorAll('.tab-btn');
    buttons.forEach(btn => {
      btn.addEventListener('click', () => {
        const targetId = btn.dataset.tab;
        const container = btn.closest('.tab-wrapper') || document;

        // Deactivate all
        buttons.forEach(b => b.classList.remove('active'));
        container.querySelectorAll('.tab-panel').forEach(p => p.classList.remove('active'));

        // Activate selected
        btn.classList.add('active');
        const panel = container.querySelector(`#${targetId}`);
        if (panel) panel.classList.add('active');
      });
    });

    // Activate first by default
    const firstBtn = tabsEl.querySelector('.tab-btn');
    if (firstBtn && !tabsEl.querySelector('.tab-btn.active')) {
      firstBtn.click();
    }
  });
}

document.addEventListener('DOMContentLoaded', initTabs);

/* ── Toast Notifications ────────────────────────────────── */
const Toast = {
  container: null,

  init() {
    this.container = document.querySelector('.toast-container');
    if (!this.container) {
      this.container = document.createElement('div');
      this.container.className = 'toast-container';
      document.body.appendChild(this.container);
    }
    // Show Django messages as toasts if present
    document.querySelectorAll('.django-message').forEach(msg => {
      this.show(msg.dataset.message, msg.dataset.type || 'info');
    });
    document.querySelectorAll('.messages-container .alert[data-toast-message]').forEach(el => {
      this.show(el.dataset.toastMessage, el.dataset.toastType || 'info', 5500);
    });
  },

  show(message, type = 'info', duration = 4000) {
    const icons = {
      success: '✓',
      danger: '✕',
      warning: '⚠',
      info: 'ℹ',
    };

    const colors = {
      success: 'var(--success)',
      danger:  'var(--danger)',
      warning: 'var(--warning)',
      info:    'var(--info)',
    };

    const toast = document.createElement('div');
    toast.className = `toast ${type}`;
    const iconSpan = document.createElement('span');
    iconSpan.style.cssText = `color:${colors[type] || colors.info};font-size:16px;font-weight:700;flex-shrink:0;`;
    iconSpan.textContent = icons[type] || icons.info;
    const msgSpan = document.createElement('span');
    msgSpan.style.flex = '1';
    msgSpan.textContent = String(message ?? '');
    const closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.style.cssText = 'background:none;border:none;color:var(--text-muted);font-size:16px;line-height:1;padding:0;margin-left:8px;cursor:pointer;';
    closeBtn.textContent = '×';
    closeBtn.addEventListener('click', () => toast.remove());
    toast.append(iconSpan, msgSpan, closeBtn);

    this.container.appendChild(toast);

    setTimeout(() => {
      toast.style.opacity = '0';
      toast.style.transform = 'translateX(100%)';
      toast.style.transition = 'all 0.3s ease';
      setTimeout(() => toast.remove(), 300);
    }, duration);
  }
};

document.addEventListener('DOMContentLoaded', () => Toast.init());

/* ── Table Row Click ────────────────────────────────────── */
document.addEventListener('DOMContentLoaded', () => {
  document.querySelectorAll('tr[data-href]').forEach(row => {
    row.style.cursor = 'pointer';
    row.addEventListener('click', (e) => {
      if (e.target.closest('a, button, .td-actions, input')) return;
      window.location.href = row.dataset.href;
    });
  });
});

/* ── Filter Persistence (sessionStorage) ────────────────── */
const FilterManager = {
  save(formId) {
    const form = document.getElementById(formId);
    if (!form) return;
    const data = {};
    new FormData(form).forEach((v, k) => data[k] = v);
    sessionStorage.setItem(`filters_${formId}`, JSON.stringify(data));
  },

  restore(formId) {
    const stored = sessionStorage.getItem(`filters_${formId}`);
    if (!stored) return;
    const data = JSON.parse(stored);
    const form = document.getElementById(formId);
    if (!form) return;
    Object.entries(data).forEach(([k, v]) => {
      const el = form.elements[k];
      if (el) el.value = v;
    });
  }
};

/* ── Inline Search Filter ───────────────────────────────── */
document.addEventListener('DOMContentLoaded', () => {
  const searchInputs = document.querySelectorAll('[data-search-table]');
  searchInputs.forEach(input => {
    const tableId = input.dataset.searchTable;
    const table = document.getElementById(tableId);
    if (!table) return;

    input.addEventListener('input', () => {
      const query = input.value.toLowerCase().trim();
      table.querySelectorAll('tbody tr').forEach(row => {
        const text = row.textContent.toLowerCase();
        row.style.display = query && !text.includes(query) ? 'none' : '';
      });
    });
  });
});

/* ── Safe Confirm Dialogs (no inline JS injection) ──────── */
document.addEventListener('DOMContentLoaded', () => {
  if (typeof window.dgConfirmPopup === 'function') return;
  document.querySelectorAll('form[data-confirm-msg]').forEach(form => {
    form.addEventListener('submit', (e) => {
      if (!window.confirm(form.dataset.confirmMsg || 'Are you sure?')) {
        e.preventDefault();
      }
    });
  });
});

/* ── Formula-Safe CSV Export Helper ─────────────────────── */
window.safeExportTable = function (id, filename) {
  const rows = document.querySelectorAll('#' + id + ' tr');
  const csv = Array.from(rows).map(r =>
    Array.from(r.querySelectorAll('th,td')).slice(0, -1).map(c => {
      let val = (c.textContent || '').trim();
      if (/^[=+\-@\t\r\n]/.test(val)) val = "'" + val;
      return `"${val.replace(/"/g, '""')}"`;
    }).join(',')
  ).join('\n');
  const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8;' }));
  const a = Object.assign(document.createElement('a'), { href: url, download: filename });
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
};

/* ── Confirm Button Loading State ───────────────────────── */
document.addEventListener('DOMContentLoaded', () => {
  document.querySelectorAll('form[data-confirm]').forEach(form => {
    form.addEventListener('submit', (e) => {
      const submitBtn = e.submitter || form.querySelector('[type="submit"]');
      if (!submitBtn) return;
      if (submitBtn.name && !form.querySelector(`input[type="hidden"][data-submitter-clone="1"][name="${submitBtn.name}"]`)) {
        const hidden = document.createElement('input');
        hidden.type = 'hidden';
        hidden.name = submitBtn.name;
        hidden.value = submitBtn.value;
        hidden.dataset.submitterClone = '1';
        form.appendChild(hidden);
      }
      setTimeout(() => {
        form.querySelectorAll('[type="submit"]').forEach(btn => { btn.disabled = true; });
        submitBtn.innerHTML = `<span style="display:inline-flex;align-items:center;gap:8px;">
          <svg class="spin" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <path d="M21 12a9 9 0 1 1-6.219-8.56"/>
          </svg>
          Processing…
        </span>`;
      }, 0);
    });
  });
});

/* ── Sort Table Columns ─────────────────────────────────── */
document.addEventListener('DOMContentLoaded', () => {
  document.querySelectorAll('th[data-sort]').forEach(th => {
    th.style.cursor = 'pointer';
    th.style.userSelect = 'none';
    th.addEventListener('click', () => {
      const table = th.closest('table');
      const colIndex = Array.from(th.parentElement.children).indexOf(th);
      const tbody = table.querySelector('tbody');
      const rows = Array.from(tbody.querySelectorAll('tr'));
      const ascending = th.dataset.sortDir !== 'asc';
      th.dataset.sortDir = ascending ? 'asc' : 'desc';

      // Reset other headers
      table.querySelectorAll('th[data-sort]').forEach(h => {
        if (h !== th) { delete h.dataset.sortDir; h.querySelector('.sort-icon')?.remove(); }
      });

      rows.sort((a, b) => {
        const av = a.children[colIndex]?.textContent?.trim() || '';
        const bv = b.children[colIndex]?.textContent?.trim() || '';
        const an = parseFloat(av.replace(/[^0-9.-]/g, ''));
        const bn = parseFloat(bv.replace(/[^0-9.-]/g, ''));
        if (!isNaN(an) && !isNaN(bn)) return ascending ? an - bn : bn - an;
        return ascending ? av.localeCompare(bv) : bv.localeCompare(av);
      });

      rows.forEach(r => tbody.appendChild(r));
    });
  });
});

function parseValidatedChartData(canvas) {
  if (!canvas || !canvas.dataset.labels || !canvas.dataset.values) return null;
  try {
    const labels = JSON.parse(canvas.dataset.labels);
    const rawValues = JSON.parse(canvas.dataset.values);
    if (!Array.isArray(labels) || !Array.isArray(rawValues)) return null;
    if (labels.length === 0 || labels.length !== rawValues.length) return null;
    const values = rawValues.map(Number);
    if (values.some(v => !Number.isFinite(v))) return null;
    return { labels, values };
  } catch (e) {
    return null;
  }
}

function formatRupeeTick(value) {
  const num = Number(value);
  if (!Number.isFinite(num)) return '';
  if (Math.abs(num) >= 1000) {
    return '₹' + (num / 1000).toFixed(1).replace(/\.0$/, '') + 'k';
  }
  return '₹' + num;
}

function drawFallbackLineChart(canvas, labels, values) {
  const wrap = canvas.parentElement;
  const w = Math.max(320, wrap ? wrap.clientWidth : 520);
  const h = Math.max(200, wrap ? wrap.clientHeight : 250);
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext('2d');
  if (!ctx) return;

  const padL = 56, padR = 34, padT = 18, padB = 34;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;
  const maxVal = Math.max(1, ...values);

  ctx.clearRect(0, 0, w, h);
  ctx.font = '11px "Plus Jakarta Sans", sans-serif';
  ctx.strokeStyle = '#E2E8F0';
  ctx.fillStyle = '#64748B';
  ctx.lineWidth = 1;

  for (let i = 0; i <= 4; i++) {
    const y = padT + (plotH * i) / 4;
    ctx.beginPath();
    ctx.moveTo(padL, y);
    ctx.lineTo(w - padR, y);
    ctx.stroke();
    const tickVal = maxVal * (1 - i / 4);
    ctx.textAlign = 'right';
    ctx.fillText(formatRupeeTick(Math.round(tickVal)), padL - 8, y + 4);
  }

  const pts = values.map((v, idx) => ({
    x: padL + (values.length > 1 ? (plotW * idx) / (values.length - 1) : plotW / 2),
    y: padT + plotH - (v / maxVal) * plotH,
  }));

  if (pts.length) {
    ctx.beginPath();
    ctx.moveTo(pts[0].x, padT + plotH);
    pts.forEach(p => ctx.lineTo(p.x, p.y));
    ctx.lineTo(pts[pts.length - 1].x, padT + plotH);
    ctx.closePath();
    ctx.fillStyle = 'rgba(6, 182, 212, 0.14)';
    ctx.fill();

    ctx.beginPath();
    pts.forEach((p, idx) => (idx === 0 ? ctx.moveTo(p.x, p.y) : ctx.lineTo(p.x, p.y)));
    ctx.strokeStyle = '#06B6D4';
    ctx.lineWidth = 2.5;
    ctx.stroke();

    pts.forEach((p, idx) => {
      ctx.beginPath();
      ctx.arc(p.x, p.y, 3.5, 0, Math.PI * 2);
      ctx.fillStyle = '#0E7490';
      ctx.fill();
      if (idx % Math.max(1, Math.ceil(labels.length / 6)) === 0 || idx === labels.length - 1) {
        ctx.fillStyle = '#64748B';
        ctx.textAlign = 'center';
        ctx.fillText(String(labels[idx] || ''), p.x, h - 10);
      }
    });
  }
}

function drawFallbackDonutChart(canvas, labels, values) {
  const wrap = canvas.parentElement;
  const w = Math.max(260, wrap ? wrap.clientWidth : 320);
  const h = Math.max(220, wrap ? wrap.clientHeight : 250);
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext('2d');
  if (!ctx) return;

  const palette = ['#06B6D4', '#2563EB', '#0D9488', '#D97706', '#16A34A'];
  const total = Math.max(1, values.reduce((a, b) => a + b, 0));
  const cx = w / 2;
  const cy = (h - 40) / 2;
  const r = Math.max(40, Math.min(cx, cy) - 16);
  let angle = -Math.PI / 2;

  ctx.clearRect(0, 0, w, h);
  values.forEach((val, idx) => {
    const slice = (val / total) * Math.PI * 2;
    ctx.beginPath();
    ctx.arc(cx, cy, r, angle, angle + slice);
    ctx.arc(cx, cy, r * 0.68, angle + slice, angle, true);
    ctx.closePath();
    ctx.fillStyle = palette[idx % palette.length];
    ctx.fill();
    angle += slice;
  });

  ctx.font = '600 12px "Plus Jakarta Sans", sans-serif';
  ctx.textAlign = 'center';
  ctx.fillStyle = '#0F172A';
  ctx.fillText(`${total} active`, cx, cy + 4);

  let lx = Math.max(12, cx - (labels.length * 46));
  labels.forEach((lbl, idx) => {
    ctx.fillStyle = palette[idx % palette.length];
    ctx.fillRect(lx, h - 22, 10, 10);
    ctx.fillStyle = '#475569';
    ctx.textAlign = 'left';
    ctx.fillText(`${lbl} (${values[idx]})`, lx + 14, h - 13);
    lx += ctx.measureText(`${lbl} (${values[idx]})`).width + 28;
  });
}

function drawFallbackBarChart(canvas, labels, values) {
  const wrap = canvas.parentElement;
  const w = Math.max(320, wrap ? wrap.clientWidth : 480);
  const h = Math.max(200, wrap ? wrap.clientHeight : 250);
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext('2d');
  if (!ctx) return;

  const padL = 40, padR = 20, padT = 18, padB = 34;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;
  const maxVal = Math.max(1, ...values);

  ctx.clearRect(0, 0, w, h);
  ctx.font = '11px "Plus Jakarta Sans", sans-serif';
  ctx.strokeStyle = '#E2E8F0';
  ctx.lineWidth = 1;

  for (let i = 0; i <= 4; i++) {
    const y = padT + (plotH * i) / 4;
    ctx.beginPath();
    ctx.moveTo(padL, y);
    ctx.lineTo(w - padR, y);
    ctx.stroke();
    ctx.fillStyle = '#64748B';
    ctx.textAlign = 'right';
    ctx.fillText(String(Math.round(maxVal * (1 - i / 4))), padL - 8, y + 4);
  }

  const slotW = plotW / Math.max(1, values.length);
  const barW = Math.max(8, Math.min(28, slotW * 0.6));
  values.forEach((v, idx) => {
    const bh = (v / maxVal) * plotH;
    const x = padL + slotW * idx + (slotW - barW) / 2;
    const y = padT + plotH - bh;
    ctx.fillStyle = '#06B6D4';
    ctx.fillRect(x, y, barW, bh);
    if (idx % Math.max(1, Math.ceil(labels.length / 6)) === 0 || idx === labels.length - 1) {
      ctx.fillStyle = '#64748B';
      ctx.textAlign = 'center';
      ctx.fillText(String(labels[idx] || ''), x + barW / 2, h - 10);
    }
  });
}

/* ── Chart.js Defaults (applies globally if Chart.js loaded, with Canvas fallback) */
document.addEventListener('DOMContentLoaded', () => {
  const revenueCtx = document.getElementById('revenueChart');
  const revenueData = parseValidatedChartData(revenueCtx);
  const subsCtx = document.getElementById('subsChart');
  const subsData = parseValidatedChartData(subsCtx);
  const growthCtx = document.getElementById('growthChart');
  const growthData = parseValidatedChartData(growthCtx);

  if (typeof Chart === 'undefined') {
    if (revenueCtx && revenueData) drawFallbackLineChart(revenueCtx, revenueData.labels, revenueData.values);
    if (subsCtx && subsData) drawFallbackDonutChart(subsCtx, subsData.labels, subsData.values);
    if (growthCtx && growthData) drawFallbackBarChart(growthCtx, growthData.labels, growthData.values);
    return;
  }

  Chart.defaults.color = '#64748b';
  Chart.defaults.borderColor = '#e2e8f0';
  Chart.defaults.font.family = "'Plus Jakarta Sans', sans-serif";

  if (revenueCtx && revenueData) {
    new Chart(revenueCtx, {
      type: 'line',
      data: {
        labels: revenueData.labels,
        datasets: [{
          label: 'Revenue',
          data: revenueData.values,
          borderColor: '#06B6D4',
          backgroundColor: 'rgba(6, 182, 212, 0.12)',
          borderWidth: 2.5,
          fill: true,
          tension: 0.38,
          pointBackgroundColor: '#0E7490',
          pointRadius: 3,
          pointHoverRadius: 6,
        }]
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        animation: { duration: 250 },
        plugins: { legend: { display: false } },
        scales: {
          x: { grid: { color: '#e2e8f0' } },
          y: { beginAtZero: true, grid: { color: '#e2e8f0' }, ticks: { callback: formatRupeeTick } }
        }
      }
    });
  }

  if (subsCtx && subsData) {
    new Chart(subsCtx, {
      type: 'doughnut',
      data: {
        labels: subsData.labels,
        datasets: [{
          data: subsData.values,
          backgroundColor: ['#06B6D4','#2563EB','#0D9488','#D97706'],
          borderColor: '#ffffff',
          borderWidth: 3,
          hoverOffset: 6,
        }]
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        animation: { duration: 250 },
        cutout: '72%',
        plugins: {
          legend: {
            position: 'bottom',
            labels: { padding: 16, usePointStyle: true, pointStyleWidth: 8, font: { size: 12 } }
          }
        }
      }
    });
  }

  if (growthCtx && growthData) {
    new Chart(growthCtx, {
      type: 'bar',
      data: {
        labels: growthData.labels,
        datasets: [{
          label: 'New Institutions',
          data: growthData.values,
          backgroundColor: 'rgba(6, 182, 212, 0.72)',
          borderColor: '#0E7490',
          borderWidth: 1,
          borderRadius: 6,
        }]
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        animation: { duration: 250 },
        plugins: { legend: { display: false } },
        scales: {
          x: { grid: { display: false } },
          y: { beginAtZero: true, grid: { color: '#e2e8f0' }, ticks: { precision: 0 } }
        }
      }
    });
  }

  // Usage bar chart
  const usageCtx = document.getElementById('usageChart');
  const usageData = parseValidatedChartData(usageCtx);
  if (usageCtx && usageData) {
    new Chart(usageCtx, {
      type: 'bar',
      data: {
        labels: usageData.labels,
        datasets: [{
          label: 'Subscriptions',
          data: usageData.values,
          backgroundColor: ['rgba(13,148,136,0.75)','rgba(5,150,105,0.75)','rgba(217,119,6,0.75)','rgba(2,132,199,0.75)'],
          borderColor: ['#0d9488','#059669','#d97706','#0284c7'],
          borderWidth: 1,
          borderRadius: 6,
        }]
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        plugins: { legend: { display: false } },
        scales: {
          x: { grid: { display: false } },
          y: { beginAtZero: true, grid: { color: '#e2e8f0' } }
        }
      }
    });
  }

  // Monthly new subscribers bar chart
  const newSubsCtx = document.getElementById('newSubsChart');
  const newSubsData = parseValidatedChartData(newSubsCtx);
  if (newSubsCtx && newSubsData) {
    new Chart(newSubsCtx, {
      type: 'bar',
      data: {
        labels: newSubsData.labels,
        datasets: [{
          label: 'New Subscriptions',
          data: newSubsData.values,
          backgroundColor: 'rgba(13,148,136,0.65)',
          borderColor: '#0d9488',
          borderWidth: 1,
          borderRadius: 5,
        }]
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        plugins: { legend: { display: false } },
        scales: {
          x: { grid: { display: false } },
          y: { beginAtZero: true, grid: { color: '#e2e8f0' }, ticks: { precision: 0 } }
        }
      }
    });
  }

  // Transaction volume chart
  const txCtx = document.getElementById('txChart');
  const txData = parseValidatedChartData(txCtx);
  if (txCtx && txData) {
    new Chart(txCtx, {
      type: 'line',
      data: {
        labels: txData.labels,
        datasets: [{
          label: 'Transactions',
          data: txData.values,
          borderColor: '#0d9488',
          backgroundColor: 'rgba(13,148,136,0.10)',
          fill: true,
          tension: 0.4,
          borderWidth: 2,
          pointBackgroundColor: '#0d9488',
          pointRadius: 3,
        }]
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        plugins: { legend: { display: false } },
        scales: {
          x: { grid: { color: '#e2e8f0' } },
          y: { beginAtZero: true, grid: { color: '#e2e8f0' }, ticks: { precision: 0 } }
        }
      }
    });
  }
});

/* ── Spin animation ─────────────────────────────────────── */
const spinStyle = document.createElement('style');
spinStyle.textContent = `
  @keyframes spin { to { transform: rotate(360deg); } }
  .spin { animation: spin 0.8s linear infinite; }
  #sidebar-overlay {
    display: none; position: fixed; inset: 0;
    background: rgba(0,0,0,0.5); z-index: 99;
    backdrop-filter: blur(2px);
  }
  #sidebar-overlay.active { display: block; }
`;
document.head.appendChild(spinStyle);

/* ── Settings Tab Navigation ────────────────────────────── */
document.addEventListener('DOMContentLoaded', () => {
  const settingsNav = document.querySelectorAll('.settings-nav-item');
  if (!settingsNav.length) return;

  settingsNav.forEach(item => {
    item.addEventListener('click', () => {
      const target = item.dataset.section;

      // Update nav active state
      settingsNav.forEach(n => n.classList.remove('active'));
      item.classList.add('active');

      // Show the matching section
      document.querySelectorAll('.settings-section').forEach(sec => {
        sec.classList.toggle('active', sec.id === target);
      });

      // Persist selection
      sessionStorage.setItem('settings_section', target);
    });
  });

  // Restore last visited section
  const saved = sessionStorage.getItem('settings_section');
  const toActivate = saved
    ? document.querySelector(`.settings-nav-item[data-section="${saved}"]`)
    : settingsNav[0];
  if (toActivate) toActivate.click();
});

/* ── Global Search (topbar) ─────────────────────────────── */
document.addEventListener('DOMContentLoaded', () => {
  const searchInput = document.getElementById('global-search');
  if (!searchInput) return;

  // Build quick-search index directly from the permission-filtered sidebar nav links
  const visibleRoutes = Array.from(document.querySelectorAll('.sidebar-nav a.nav-item[href]'))
    .map(a => ({
      label: (a.textContent || '').trim(),
      url: a.getAttribute('href'),
    }))
    .filter(r => r.label && r.url);

  // Build dropdown
  const dropdown = document.createElement('div');
  dropdown.setAttribute('role', 'listbox');
  dropdown.style.cssText = `
    position:absolute; top:calc(100% + 6px); left:0; right:0;
    background:var(--bg-surface); border:1px solid var(--border);
    border-radius:var(--radius-md); box-shadow:var(--shadow-md);
    overflow:hidden; z-index:200; display:none;
  `;
  searchInput.parentElement.style.position = 'relative';
  searchInput.parentElement.appendChild(dropdown);

  searchInput.addEventListener('input', () => {
    const q = searchInput.value.toLowerCase().trim();
    dropdown.replaceChildren();
    if (!q) { dropdown.style.display = 'none'; return; }

    const matches = visibleRoutes.filter(r => r.label.toLowerCase().includes(q));
    if (!matches.length) { dropdown.style.display = 'none'; return; }

    matches.forEach(r => {
      const item = document.createElement('a');
      item.href = r.url;
      item.textContent = r.label;
      item.style.cssText = `
        display:block; padding:9px 14px; font-size:13px;
        color:var(--text-primary); border-bottom:1px solid var(--border);
        transition:background var(--transition);
      `;
      item.onmouseover = () => item.style.background = 'var(--bg-hover)';
      item.onmouseout  = () => item.style.background = '';
      dropdown.appendChild(item);
    });

    dropdown.style.display = 'block';
  });

  // Close on outside click
  document.addEventListener('click', e => {
    if (!searchInput.parentElement.contains(e.target)) {
      dropdown.style.display = 'none';
      searchInput.value = '';
    }
  });

  // Keyboard navigation
  searchInput.addEventListener('keydown', e => {
    const items = dropdown.querySelectorAll('a');
    if (!items.length) return;
    if (e.key === 'ArrowDown') { e.preventDefault(); items[0].focus(); }
    if (e.key === 'Escape')    { dropdown.style.display = 'none'; searchInput.value = ''; }
  });

  dropdown.addEventListener('keydown', e => {
    const items = [...dropdown.querySelectorAll('a')];
    const idx   = items.indexOf(document.activeElement);
    if (e.key === 'ArrowDown')  { e.preventDefault(); items[Math.min(idx+1, items.length-1)]?.focus(); }
    if (e.key === 'ArrowUp')    { e.preventDefault(); idx > 0 ? items[idx-1].focus() : searchInput.focus(); }
    if (e.key === 'Escape')     { dropdown.style.display = 'none'; searchInput.focus(); }
  });
});

/* ── Settings: unsaved changes warning ───────────────────── */
document.addEventListener('DOMContentLoaded', () => {
  const settingsForms = document.querySelectorAll('.settings-section form');
  let dirty = false;

  settingsForms.forEach(form => {
    form.addEventListener('change', () => { dirty = true; });
    form.addEventListener('submit', () => { dirty = false; });
  });

  window.addEventListener('beforeunload', e => {
    if (dirty) {
      e.preventDefault();
      e.returnValue = '';
    }
  });
});
// Do not leave cached staff pages visible after logging out.
window.addEventListener('pageshow', function(event) {
  if (!event.persisted) return;
  try {
    if (sessionStorage.getItem('dg-signed-out') === '1') {
      window.location.replace('/');
      return;
    }
  } catch (_) {}
  window.location.reload();
});

