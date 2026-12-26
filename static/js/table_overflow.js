(function () {
  "use strict";

  var wrapperSelector = [
    ".table-responsive",
    ".table-wrap",
    ".rpt-table-wrap",
    ".members-table-wrapper",
    ".fin-table-wrap",
    ".al-table-responsive",
    ".mini-table-wrap",
    ".preview-table-wrap",
    ".overdue-table-wrapper",
    ".data-table-wrap",
    ".books-table-wrap",
    ".pb-table-wrap",
    ".table-wrapper",
    ".dg-table-viewport",
    ".scroll",
    'div[style*="overflow-x:auto"]',
    'div[style*="overflow-x: auto"]'
  ].join(",");

  function initRowSelection() {
    if (document.documentElement.dataset.dgRowSelectInit) return;
    document.documentElement.dataset.dgRowSelectInit = "1";

    function syncRowHighlight(cb) {
      var row = cb && cb.closest("tbody tr");
      if (row) row.classList.toggle("dg-row-selected", !!cb.checked);
    }

    // Initialize existing checked rows
    document.querySelectorAll('table tbody tr input[type="checkbox"]').forEach(syncRowHighlight);

    document.addEventListener("change", function (e) {
      var target = e.target;
      if (target && target.matches && target.matches('table tbody tr input[type="checkbox"]')) {
        syncRowHighlight(target);
      }
    });

    // Support Ctrl+Click (or Cmd+Click) anywhere on a selectable table row,
    // plus generous hit-target clicking anywhere inside the leading checkbox cell.
    document.addEventListener("click", function (e) {
      var cell = e.target && e.target.closest ? e.target.closest("tbody td.td-check, tbody td.dg-sticky-check") : null;
      if (cell && !e.target.closest("input, label, a, button")) {
        var cellCb = cell.querySelector('input[type="checkbox"]:not(:disabled)');
        if (cellCb) {
          cellCb.checked = !cellCb.checked;
          cellCb.dispatchEvent(new Event("change", { bubbles: true }));
          return;
        }
      }

      if (!(e.ctrlKey || e.metaKey)) return;
      var row = e.target && e.target.closest ? e.target.closest("table tbody tr") : null;
      if (!row) return;
      if (e.target.closest("a, button, input, select, textarea, label")) return;

      var rowCb = row.querySelector('input[type="checkbox"]:not(:disabled)');
      if (!rowCb) return;

      e.preventDefault();
      rowCb.checked = !rowCb.checked;
      rowCb.dispatchEvent(new Event("change", { bubbles: true }));
    });
  }

  function start() {
    var framePending = false;

    initRowSelection();

    document.querySelectorAll("table").forEach(function (table) {
      if (table.closest(wrapperSelector)) return;
      var parent = table.parentElement;
      if (!parent || table.scrollWidth <= parent.clientWidth + 2) return;
      var wrapper = document.createElement("div");
      wrapper.className = "dg-table-viewport";
      table.parentNode.insertBefore(wrapper, table);
      wrapper.appendChild(table);
    });

    function updatePinnedColumns(table) {
      var head = table.tHead && table.tHead.rows.length ? table.tHead.rows[0] : null;
      if (!head) return;
      var headers = Array.from(head.cells);
      var checkIndex = -1;
      var actionIndex = -1;
      var statusIndex = -1;

      if (headers.length && (
        headers[0].classList.contains("th-check") ||
        headers[0].querySelector('input[type="checkbox"]') ||
        (table.tBodies[0] && table.tBodies[0].rows[0] && table.tBodies[0].rows[0].cells[0] &&
         table.tBodies[0].rows[0].cells[0].querySelector('input[type="checkbox"]'))
      )) {
        checkIndex = 0;
      }

      headers.forEach(function (cell, index) {
        var label = (cell.textContent || "").replace(/\s+/g, " ").trim().toLowerCase();
        if (cell.classList.contains("th-actions") || /^(admin )?actions?$/.test(label)) actionIndex = index;
        if (cell.classList.contains("th-status") || /\bstatus\b/.test(label)) statusIndex = index;
      });
      if (checkIndex < 0 && actionIndex < 0 && statusIndex < 0) return;

      table.classList.add("dg-fixed-columns");
      var rows = Array.from(table.rows);
      [checkIndex, actionIndex, statusIndex].forEach(function (columnIndex, idx) {
        if (columnIndex < 0) return;
        var cls = idx === 0 ? "dg-sticky-check" : (idx === 1 ? "dg-sticky-actions" : "dg-sticky-status");
        rows.forEach(function (row) {
          if (Array.from(row.cells).some(function (cell) { return cell.colSpan > 1; })) return;
          var cell = row.cells[columnIndex];
          if (cell) cell.classList.add(cls);
        });
      });

      // Mark rows with checkboxes so CSS can provide subtle pointer/hover feedback
      if (table.tBodies[0]) {
        Array.from(table.tBodies[0].rows).forEach(function (row) {
          if (row.querySelector('input[type="checkbox"]:not(:disabled)')) {
            row.setAttribute("data-selectable", "true");
          }
        });
      }

      if (actionIndex >= 0) {
        var actionWidth = Math.ceil(Math.max.apply(null, rows.map(function (row) {
          if (Array.from(row.cells).some(function (cell) { return cell.colSpan > 1; })) return 0;
          var cell = row.cells[actionIndex];
          return cell ? cell.getBoundingClientRect().width : 0;
        })));
        if (actionWidth > 0) table.style.setProperty("--dg-actions-width", actionWidth + "px");
      }
    }

    function ensureStickyScrollbar(wrapper) {
      if (wrapper._dgXbar) return wrapper._dgXbar;
      if (!wrapper.parentNode) return null;

      var bar = document.createElement("div");
      bar.className = "dg-sticky-xbar";
      bar.setAttribute("aria-hidden", "true");
      bar.hidden = true;

      var track = document.createElement("div");
      track.className = "dg-sticky-xbar__track";

      var spacer = document.createElement("div");
      spacer.className = "dg-sticky-xbar__spacer";
      track.appendChild(spacer);

      var hint = document.createElement("div");
      hint.className = "dg-sticky-xbar__hint";
      hint.textContent = "Scroll columns horizontally";

      bar.appendChild(track);
      bar.appendChild(hint);

      wrapper.parentNode.insertBefore(bar, wrapper.nextSibling);

      var syncing = false;
      track.addEventListener("scroll", function () {
        if (syncing) return;
        syncing = true;
        wrapper.scrollLeft = track.scrollLeft;
        window.requestAnimationFrame(function () { syncing = false; });
      }, { passive: true });

      wrapper.addEventListener("scroll", function () {
        if (syncing) return;
        syncing = true;
        track.scrollLeft = wrapper.scrollLeft;
        window.requestAnimationFrame(function () { syncing = false; });
      }, { passive: true });

      wrapper._dgXbar = { bar: bar, track: track, spacer: spacer };
      return wrapper._dgXbar;
    }

    function updateWrapper(wrapper) {
      var tables = wrapper.querySelectorAll("table");
      if (!tables.length) return;

      tables.forEach(updatePinnedColumns);

      var hasOverflow = wrapper.scrollWidth > wrapper.clientWidth + 2;
      wrapper.classList.toggle("table-scrollable", hasOverflow);
      wrapper.classList.toggle("dg-table-scroll", hasOverflow);

      var xbar = ensureStickyScrollbar(wrapper);
      if (xbar) {
        if (hasOverflow) {
          xbar.spacer.style.width = wrapper.scrollWidth + "px";
          xbar.bar.hidden = false;
          xbar.track.scrollLeft = wrapper.scrollLeft;
          wrapper.classList.add("dg-has-sticky-xbar");
        } else {
          xbar.bar.hidden = true;
          wrapper.classList.remove("dg-has-sticky-xbar");
        }
      }

      if (hasOverflow) {
        if (!wrapper.hasAttribute("tabindex")) {
          wrapper.setAttribute("tabindex", "0");
          wrapper.setAttribute("data-table-managed-tabindex", "true");
        }
        if (!wrapper.hasAttribute("aria-label")) {
          wrapper.setAttribute("aria-label", "Scrollable table. Use the horizontal scrollbar to view more columns.");
          wrapper.setAttribute("data-table-managed-label", "true");
        }
      } else {
        if (wrapper.getAttribute("data-table-managed-tabindex") === "true") {
          wrapper.removeAttribute("tabindex");
          wrapper.removeAttribute("data-table-managed-tabindex");
        }
        if (wrapper.getAttribute("data-table-managed-label") === "true") {
          wrapper.removeAttribute("aria-label");
          wrapper.removeAttribute("data-table-managed-label");
        }
      }
    }

    function updateAll() {
      framePending = false;
      document.querySelectorAll(wrapperSelector).forEach(updateWrapper);
    }

    function scheduleUpdate() {
      if (framePending) return;
      framePending = true;
      if (window.requestAnimationFrame) window.requestAnimationFrame(updateAll);
      else window.setTimeout(updateAll, 0);
    }

    updateAll();
    window.addEventListener("resize", scheduleUpdate, { passive: true });

    if (window.ResizeObserver) {
      var resizeObserver = new ResizeObserver(scheduleUpdate);
      document.querySelectorAll(wrapperSelector).forEach(function (wrapper) {
        resizeObserver.observe(wrapper);
      });
    }

    if (window.MutationObserver && document.body) {
      var mutationObserver = new MutationObserver(scheduleUpdate);
      mutationObserver.observe(document.body, {
        childList: true,
        subtree: true,
        characterData: true
      });
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start, { once: true });
  } else {
    start();
  }
})();
