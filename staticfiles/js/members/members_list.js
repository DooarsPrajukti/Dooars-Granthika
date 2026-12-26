/**
 * members/members_list.js
 * ───────────────────────
 * All-members list page JavaScript.
 * Depends on: members.js (loaded before this file in the template).
 *
 * members.js already wires:
 *   - #memberSearch  → live table row filter
 *   - #resetFilters  → form reset + URL clear
 *   - #membersTable th[data-sortable] → column sort
 *   - .delete-member-btn → confirm + postAction() delete
 *
 * This file adds any list-page-specific behaviour.
 */

'use strict';

document.addEventListener('DOMContentLoaded', () => {

  // ── Filter Panel Toggle Button ─────────────────────────────────────────────
  const toggleBtn = document.getElementById('toggleFiltersBtn');
  const filterPanel = document.getElementById('membersFilterPanel');
  const proxyButtons = document.querySelectorAll('[data-filter-proxy="#toggleFiltersBtn"]');

  function toggleFilterPanel() {
    if (!filterPanel || !toggleBtn) return;
    const willOpen = filterPanel.hidden;
    filterPanel.hidden = !willOpen;
    toggleBtn.setAttribute('aria-expanded', String(willOpen));
    proxyButtons.forEach((btn) => btn.setAttribute('aria-expanded', String(willOpen)));
    if (willOpen) {
      filterPanel.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      const firstControl = filterPanel.querySelector('select, input');
      if (firstControl) firstControl.focus();
    }
  }

  if (toggleBtn && filterPanel) {
    toggleBtn.addEventListener('click', toggleFilterPanel);
    proxyButtons.forEach((btn) => btn.addEventListener('click', toggleFilterPanel));
  }

  // ── Row click → detail page (skip if user clicks an action button/link) ────
  document.querySelectorAll('table.members-table tbody tr').forEach((row) => {
    row.style.cursor = 'pointer';
    row.addEventListener('click', (e) => {
      // Don't navigate when clicking action icons or links (like ID Card pill)
      if (e.target.closest('.table-actions') || e.target.closest('a') || e.target.closest('button')) return;
      const viewLink = row.querySelector('.action-icon.view');
      if (viewLink) window.location.href = viewLink.href;
    });
  });

  // ── Status badge colour refresh (in case CSS is delayed) ──────────────────
  // Already handled by CSS; no JS needed.

});
