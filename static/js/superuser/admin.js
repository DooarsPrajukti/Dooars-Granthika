/**
 * SAAS SUPERUSER DASHBOARD — admin.js
 * Handles: sidebar toggle, tabs, charts, toasts, filters, confirm dialogs
 */

/* ── Sidebar Toggle ─────────────────────────────────────── */
(function () {
  const sidebar = document.querySelector('.sidebar');
  const toggleBtn = document.getElementById('sidebar-toggle');
  const overlay = document.getElementById('sidebar-overlay');

  if (toggleBtn && sidebar) {
    toggleBtn.addEventListener('click', () => {
      sidebar.classList.toggle('open');
      if (overlay) overlay.classList.toggle('active');
    });
  }

  if (overlay) {
    overlay.addEventListener('click', () => {
      if (sidebar) sidebar.classList.remove('open');
      overlay.classList.remove('active');
    });
  }

  // Auto-close sidebar on nav item click (mobile)
  document.querySelectorAll('.nav-item').forEach(item => {
    item.addEventListener('click', () => {
      if (window.innerWidth <= 1024 && sidebar) {
        sidebar.classList.remove('open');
        if (overlay) overlay.classList.remove('active');
      }
    });
  });
})();

/* ── Active Nav Highlight ───────────────────────────────── */
document.addEventListener('DOMContentLoaded', () => {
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
      const submitBtn = form.querySelector('[type="submit"]');
      if (!submitBtn) return;
      submitBtn.disabled = true;
      submitBtn.innerHTML = `<span style="display:inline-flex;align-items:center;gap:8px;">
        <svg class="spin" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M21 12a9 9 0 1 1-6.219-8.56"/>
        </svg>
        Processing…
      </span>`;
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

/* ── Chart.js Defaults (applies globally if Chart.js loaded) */
document.addEventListener('DOMContentLoaded', () => {
  if (typeof Chart === 'undefined') return;

  Chart.defaults.color = '#64748b';
  Chart.defaults.borderColor = '#e2e8f0';
  Chart.defaults.font.family = "'Plus Jakarta Sans', sans-serif";

  // Revenue chart (requires validated backend labels & numeric values)
  const revenueCtx = document.getElementById('revenueChart');
  const revenueData = parseValidatedChartData(revenueCtx);
  if (revenueCtx && revenueData) {
    new Chart(revenueCtx, {
      type: 'line',
      data: {
        labels: revenueData.labels,
        datasets: [{
          label: 'Revenue',
          data: revenueData.values,
          borderColor: '#0d9488',
          backgroundColor: 'rgba(13,148,136,0.10)',
          borderWidth: 2.5,
          fill: true,
          tension: 0.4,
          pointBackgroundColor: '#0d9488',
          pointRadius: 3,
          pointHoverRadius: 6,
        }]
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        plugins: { legend: { display: false } },
        scales: {
          x: { grid: { color: '#e2e8f0' } },
          y: { beginAtZero: true, grid: { color: '#e2e8f0' }, ticks: { callback: formatRupeeTick } }
        }
      }
    });
  }

  // Subscriptions donut (requires validated backend labels & numeric values)
  const subsCtx = document.getElementById('subsChart');
  const subsData = parseValidatedChartData(subsCtx);
  if (subsCtx && subsData) {
    new Chart(subsCtx, {
      type: 'doughnut',
      data: {
        labels: subsData.labels,
        datasets: [{
          data: subsData.values,
          backgroundColor: ['#059669','#d97706','#e11d48','#0d9488'],
          borderColor: '#ffffff',
          borderWidth: 3,
          hoverOffset: 6,
        }]
      },
      options: {
        responsive: true, maintainAspectRatio: false,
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

  // Map of search terms to urls — extend as needed
  // Routes are tagged with requiredRole: 'superuser' | 'manager' | 'all'
  const routes = [
    { label: 'Dashboard',         url: '/superuser/',                    role: 'all' },
    { label: 'Libraries',         url: '/superuser/libraries/',          role: 'superuser' },
    { label: 'Subscriptions',     url: '/superuser/subscriptions/',      role: 'superuser' },
    { label: 'Plans',             url: '/superuser/plans/',              role: 'superuser' },
    { label: 'Transactions',      url: '/superuser/transactions/',       role: 'superuser' },
    { label: 'Invoices',          url: '/superuser/invoices/',           role: 'superuser' },
    { label: 'Revenue Report',    url: '/superuser/reports/revenue/',    role: 'superuser' },
    { label: 'Usage Overview',    url: '/superuser/reports/usage/',      role: 'superuser' },
    { label: 'Staff',             url: '/superuser/staff/',              role: 'all' },
    { label: 'Add Staff',         url: '/superuser/staff/add/',          role: 'manager' },
    { label: 'Roles',             url: '/superuser/roles/',              role: 'superuser' },
    { label: 'Tasks',             url: '/superuser/tasks/',              role: 'all' },
    { label: 'Settings',          url: '/superuser/settings/',           role: 'superuser' },
  ];

  // Detect current user role from a data attribute on <body> set by the base template
  const isSuperuser = document.body.dataset.superuser === 'true';
  const isManager   = document.body.dataset.manager   === 'true';

  const visibleRoutes = routes.filter(r => {
    if (r.role === 'all')       return true;
    if (r.role === 'superuser') return isSuperuser;
    if (r.role === 'manager')   return isSuperuser || isManager;
    return false;
  });

  // Build dropdown
  const dropdown = document.createElement('div');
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
    dropdown.innerHTML = '';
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