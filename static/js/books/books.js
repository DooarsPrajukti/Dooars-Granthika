/* =============================================================
   books.js  —  Dooars Granthika  |  Books module shared JS
   Place at:  static/js/books/books.js

   Handles:
     1. Animated stat counters  (data-count attributes)
     2. Animated progress bars  (data-width attributes)
     3. Client-side table sort  (books list page)
     4. Client-side search highlight
   ============================================================= */

"use strict";

(function () {

  /* ─────────────────────────────────────────────────────────
     1.  STAT COUNTER ANIMATION
         Counts up from 0 to [data-count] over ~900 ms.
  ───────────────────────────────────────────────────────── */

  function animateCounters() {
    var counters = document.querySelectorAll("[data-count]");
    if (!counters.length) return;

    counters.forEach(function (el) {
      var target   = parseInt(el.getAttribute("data-count"), 10);
      if (isNaN(target)) return;

      var duration = 900;
      var start    = performance.now();

      function step(now) {
        var elapsed  = now - start;
        var progress = Math.min(elapsed / duration, 1);
        var eased    = 1 - Math.pow(1 - progress, 3);   // ease-out cubic
        el.textContent = Math.round(eased * target);
        if (progress < 1) requestAnimationFrame(step);
      }
      requestAnimationFrame(step);
    });
  }


  /* ─────────────────────────────────────────────────────────
     2.  PROGRESS BAR ANIMATION
         Transitions each [data-width] segment from 0 → N%.
         The slight delay lets the browser paint width:0%
         before the CSS transition fires.
  ───────────────────────────────────────────────────────── */

  function animateProgressBars() {
    var segments = document.querySelectorAll("[data-width]");
    if (!segments.length) return;

    setTimeout(function () {
      segments.forEach(function (el) {
        var w = parseFloat(el.getAttribute("data-width"));
        if (!isNaN(w)) el.style.width = w + "%";
      });
    }, 120);
  }


  /* ─────────────────────────────────────────────────────────
     3.  CLIENT-SIDE TABLE SORT
         Click any <th data-sort-col="N"> to sort by column N.
  ───────────────────────────────────────────────────────── */

  function initTableSort() {
    var tables = document.querySelectorAll(".books-table");
    tables.forEach(function (table) {
      var ths   = table.querySelectorAll("thead th[data-sort-col]");
      var tbody = table.querySelector("tbody");
      if (!ths.length || !tbody) return;

      var currentCol = null, ascending = true;

      ths.forEach(function (th) {
        th.addEventListener("click", function () {
          var col = parseInt(th.getAttribute("data-sort-col"), 10);
          if (currentCol === col) { ascending = !ascending; }
          else { currentCol = col; ascending = true; }

          ths.forEach(function (h) { h.classList.remove("sorted"); });
          th.classList.add("sorted");

          var rows = Array.from(tbody.querySelectorAll("tr"));
          rows.sort(function (a, b) {
            var at = a.cells[col] ? a.cells[col].textContent.trim() : "";
            var bt = b.cells[col] ? b.cells[col].textContent.trim() : "";
            var an = parseFloat(at.replace(/[^0-9.\-]/g, ""));
            var bn = parseFloat(bt.replace(/[^0-9.\-]/g, ""));
            var res = (!isNaN(an) && !isNaN(bn))
              ? an - bn
              : at.localeCompare(bt, undefined, { sensitivity: "base" });
            return ascending ? res : -res;
          });
          rows.forEach(function (r) { tbody.appendChild(r); });
        });
      });
    });
  }


  /* ─────────────────────────────────────────────────────────
     4.  LIVE SEARCH HIGHLIGHT
         Wraps matching text in <mark> in title cells.
  ───────────────────────────────────────────────────────── */

  function initSearchHighlight() {
    var input = document.querySelector(".search-input");
    if (!input) return;

    function escapeHtml(s) {
      return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
    }

    function highlight(q) {
      document.querySelectorAll(".book-title-cell").forEach(function (cell) {
        var plain = cell.getAttribute("data-plain") || cell.textContent;
        if (!cell.getAttribute("data-plain")) cell.setAttribute("data-plain", plain);
        if (!q) { cell.textContent = plain; return; }
        var re = new RegExp("(" + q.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + ")", "gi");
        cell.innerHTML = escapeHtml(plain).replace(re, "<mark>$1</mark>");
      });
    }

    if (input.value.trim()) highlight(input.value.trim());
    input.addEventListener("input", function () { highlight(this.value.trim()); });
  }


  /* ─────────────────────────────────────────────────────────
     INIT
  ───────────────────────────────────────────────────────── */

  function init() {
    animateCounters();
    animateProgressBars();
    initTableSort();
    initSearchHighlight();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }

})();