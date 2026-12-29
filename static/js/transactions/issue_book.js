/**
 * issue_book.js
 * Pure Manual Book Issue UI (Exact-ID lookup + live-search suggestions).
 */

(function () {
  'use strict';

  const memberInput   = document.getElementById('memberIdInput');
  const memberStatus  = document.getElementById('memberIdStatus');
  const memberError   = document.getElementById('memberIdError');
  const memberRow     = memberInput?.closest('.id-field-input-row');
  const memberPreview = document.getElementById('memberPreview');

  const bookInput   = document.getElementById('bookCopyIdInput');
  const bookStatus  = document.getElementById('bookCopyIdStatus');
  const bookError   = document.getElementById('bookCopyIdError');
  const bookRow     = bookInput?.closest('.id-field-input-row');
  const bookPreview = document.getElementById('bookPreview');

  const submitBtn = document.getElementById('submitBtn');
  const form      = document.getElementById('issueBookForm');

  let memberValid = false;
  let bookValid   = false;

  const ICON_SPIN  = '<svg viewBox="0 0 20 20" fill="none" style="animation:spin 1s linear infinite"><path d="M10 3a7 7 0 1 1 0 14A7 7 0 0 1 10 3z" stroke="#9ca3af" stroke-width="2" stroke-linecap="round" opacity=".3"/><path d="M10 3a7 7 0 0 1 7 7" stroke="#6366f1" stroke-width="2" stroke-linecap="round"/></svg><style>@keyframes spin{to{transform:rotate(360deg)}}</style>';
  const ICON_OK    = '<svg viewBox="0 0 20 20" fill="none"><circle cx="10" cy="10" r="7" fill="#10b981"/><path d="M7 10l2 2 4-4" stroke="#fff" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  const ICON_FAIL  = '<svg viewBox="0 0 20 20" fill="none"><circle cx="10" cy="10" r="7" fill="#ef4444"/><path d="M8 8l4 4M12 8l-4 4" stroke="#fff" stroke-width="1.75" stroke-linecap="round"/></svg>';
  const ICON_BLANK = '';

  function setFieldState(row, statusEl, errorEl, state, errorMsg = '') {
    row.classList.toggle('is-valid',   state === 'ok');
    row.classList.toggle('is-invalid', state === 'error');
    statusEl.innerHTML = state === 'loading' ? ICON_SPIN
                       : state === 'ok'      ? ICON_OK
                       : state === 'error'   ? ICON_FAIL
                       : ICON_BLANK;
    if (errorEl) {
      errorEl.textContent = errorMsg;
      errorEl.classList.toggle('is-hidden', !errorMsg);
    }
  }

  function clearField(row, statusEl, errorEl) {
    setFieldState(row, statusEl, errorEl, 'idle');
  }

  function lookupMember(rawVal) {
    const val = rawVal.trim().toUpperCase();
    if (!val) {
      memberValid = false;
      clearField(memberRow, memberStatus, memberError);
      hideMemberPreview();
      syncSidebarMember(null);
      return;
    }
    setFieldState(memberRow, memberStatus, memberError, 'loading');
    fetch(`${window.MEMBER_LOOKUP_URL}?member_id=${encodeURIComponent(val)}`)
      .then(r => r.ok ? r.json() : r.text().then(t => { throw new Error(`Server ${r.status}: ${t.slice(0,120)}`); }))
      .then(data => {
        if (data.found) {
          memberValid = true;
          const hiddenMember = document.getElementById('id_member');
          if (hiddenMember) hiddenMember.value = data.pk;
          setFieldState(memberRow, memberStatus, memberError, 'ok');
          showMemberPreview(data);
          syncSidebarMember(data);
        } else {
          memberValid = false;
          const hiddenMember = document.getElementById('id_member');
          if (hiddenMember) hiddenMember.value = '';
          setFieldState(memberRow, memberStatus, memberError, 'error', data.error || 'Member not found.');
          hideMemberPreview();
          syncSidebarMember(null);
        }
      })
      .catch(err => {
        memberValid = false;
        const hiddenMember = document.getElementById('id_member');
        if (hiddenMember) hiddenMember.value = '';
        setFieldState(memberRow, memberStatus, memberError, 'error', err.message || 'Lookup failed.');
        hideMemberPreview();
      });
  }

  function showMemberPreview(d) {
    if (!memberPreview) return;
    const initial  = (d.name || '?')[0].toUpperCase();
    const photo    = document.getElementById('memberPreviewPhoto');
    const initial_ = document.getElementById('memberPreviewInitial');
    if (photo && initial_) {
      initial_.textContent = initial;
      if (d.photo_url) {
        photo.onerror = () => { photo.style.display = 'none'; initial_.style.display = 'flex'; };
        photo.src = d.photo_url; photo.style.display = 'block'; initial_.style.display = 'none';
      } else {
        photo.style.display = 'none'; initial_.style.display = 'flex';
      }
    }
    document.getElementById('memberPreviewName').textContent  = d.name || '—';
    document.getElementById('memberPreviewMeta').textContent  = [d.member_id, d.role, d.status, d.department, d.course].filter(Boolean).join(' · ');
    document.getElementById('memberPreviewLoans').textContent = d.active_loans ?? '—';
    document.getElementById('memberPreviewSlots').textContent = d.slots === -1 ? '∞' : (d.slots ?? '—');
    const finesEl = document.getElementById('memberPreviewFines');
    const fine = parseFloat(d.total_due || '0');
    finesEl.textContent = fine > 0 ? '₹' + fine.toFixed(2) : '₹0';
    finesEl.style.color = fine > 0 ? '#ef4444' : 'inherit';
    memberPreview.classList.remove('is-hidden');
  }
  function hideMemberPreview() { memberPreview?.classList.add('is-hidden'); }

  function syncSidebarMember(d) {
    const empty   = document.getElementById('sidebarMemberEmpty');
    const details = document.getElementById('sidebarMemberDetails');
    if (!empty || !details) return;
    if (!d) { empty.style.display = ''; details.classList.add('is-hidden'); return; }
    empty.style.display = 'none'; details.classList.remove('is-hidden');
    const $ = id => document.getElementById(id);
    const ne = $('sidebarMemberName'),  te = $('sidebarMemberType'),
          ie = $('sidebarMemberId'),    le = $('sidebarActiveLoans'),
          ce = $('sidebarCanBorrow'),   de = $('sidebarTotalDue'),
          ee = $('sidebarMemberEmail');
    if (ne) ne.textContent = d.name       || '—';
    if (te) te.textContent = d.role        || '—';
    if (ie) ie.textContent = d.member_id   || '—';
    if (le) le.textContent = d.active_loans ?? '—';
    if (ce) {
      ce.textContent = d.slots === -1 ? '∞' : (d.slots ?? '—');
      ce.className   = `sidebar-stat__value ${(d.slots === 0) ? 'sidebar-stat__value--red' : 'sidebar-stat__value--blue'}`;
    }
    if (de) {
      const fine = parseFloat(d.total_due || '0');
      de.textContent = fine > 0 ? '₹' + fine.toFixed(2) : '₹0';
      de.className   = `sidebar-stat__value ${fine > 0 ? 'sidebar-stat__value--red' : 'sidebar-stat__value--green'}`;
    }
    if (ee) ee.textContent = d.email || '—';
    const photo   = $('sidebarMemberPhoto');
    const initial = $('sidebarMemberInitial');
    if (initial) initial.textContent = (d.name || '?')[0].toUpperCase();
    if (photo && initial) {
      if (d.photo_url) {
        photo.onerror = () => { photo.style.display = 'none'; initial.style.display = 'flex'; };
        photo.src = d.photo_url; photo.style.display = 'block'; initial.style.display = 'none';
      } else {
        photo.style.display = 'none'; initial.style.display = 'flex';
      }
    }
  }

  function lookupBook(rawVal) {
    const val = rawVal.trim().toUpperCase();
    if (!val) {
      bookValid = false;
      clearField(bookRow, bookStatus, bookError);
      hideBookPreview();
      syncSidebarBook(null);
      return;
    }
    setFieldState(bookRow, bookStatus, bookError, 'loading');
    fetch(`${window.BOOK_LOOKUP_URL}?copy_id=${encodeURIComponent(val)}`)
      .then(r => r.ok ? r.json() : r.text().then(t => { throw new Error(`Server ${r.status}: ${t.slice(0,120)}`); }))
      .then(data => {
        if (data.found) {
          bookValid = true;
          const hiddenBook = document.getElementById('id_book');
          const hiddenCopy = document.getElementById('id_book_copy');
          if (hiddenBook) hiddenBook.value = data.book_pk;
          if (hiddenCopy) hiddenCopy.value = data.copy_pk;
          setFieldState(bookRow, bookStatus, bookError, 'ok');
          showBookPreview(data);
          syncSidebarBook(data);
        } else {
          bookValid = false;
          const hiddenBook = document.getElementById('id_book');
          const hiddenCopy = document.getElementById('id_book_copy');
          if (hiddenBook) hiddenBook.value = '';
          if (hiddenCopy) hiddenCopy.value = '';
          setFieldState(bookRow, bookStatus, bookError, 'error', data.error || 'Book copy not found.');
          hideBookPreview();
          syncSidebarBook(null);
        }
      })
      .catch(err => {
        bookValid = false;
        const hiddenBook = document.getElementById('id_book');
        const hiddenCopy = document.getElementById('id_book_copy');
        if (hiddenBook) hiddenBook.value = '';
        if (hiddenCopy) hiddenCopy.value = '';
        setFieldState(bookRow, bookStatus, bookError, 'error', err.message || 'Lookup failed.');
        hideBookPreview();
      });
  }

  function showBookPreview(d) {
    if (!bookPreview) return;
    document.getElementById('bookPreviewTitle').textContent    = d.title || '—';
    document.getElementById('bookPreviewAuthor').textContent   = d.author || '—';
    document.getElementById('bookPreviewCopyMeta').textContent = `Copy #${d.copy_number ?? '—'} · ${d.copy_id ?? ''}`;
    document.getElementById('bookPreviewIsbn').textContent     = d.isbn ? `ISBN ${d.isbn}` : '';
    const coverImg = document.getElementById('bookPreviewCover');
    const coverSvg = document.getElementById('bookPreviewCoverFallback');
    if (coverImg && coverSvg) {
      if (d.cover_url) {
        coverImg.onerror = () => { coverImg.style.display = 'none'; coverSvg.style.display = 'block'; };
        coverImg.src = d.cover_url; coverImg.style.display = 'block'; coverSvg.style.display = 'none';
      } else {
        coverImg.style.display = 'none'; coverSvg.style.display = 'block';
      }
    }
    const badge = document.getElementById('bookPreviewAvailBadge');
    const avail = d.available ?? 0;
    badge.textContent = avail > 0 ? `${avail} available` : 'Unavailable';
    badge.className   = `avail-badge ${avail > 0 ? 'avail-badge--ok' : 'avail-badge--none'}`;
    bookPreview.classList.remove('is-hidden');
  }
  function hideBookPreview() { bookPreview?.classList.add('is-hidden'); }

  function syncSidebarBook(d) {
    const empty   = document.getElementById('sidebarBookEmpty');
    const details = document.getElementById('sidebarBookDetails');
    if (!empty || !details) return;
    if (!d) { empty.style.display = ''; details.classList.add('is-hidden'); return; }
    empty.style.display = 'none'; details.classList.remove('is-hidden');
    const $ = id => document.getElementById(id);
    const te = $('sidebarBookTitle'), ae = $('sidebarBookAuthor'),
          av = $('sidebarAvail'),     sh = $('sidebarShelf'),
          ce = $('sidebarBookCopies');
    if (te) te.textContent = d.title  || '—';
    if (ae) ae.textContent = d.author || '—';
    if (av) {
      const avail = d.available ?? 0;
      av.textContent = avail;
      av.className   = `sidebar-stat__value ${avail > 0 ? 'sidebar-stat__value--green' : 'sidebar-stat__value--red'}`;
    }
    if (sh) sh.textContent = d.shelf_location || '—';
    if (ce) ce.textContent = (d.available != null && d.total != null) ? `${d.available} / ${d.total}` : '—';
    const coverImg = $('sidebarBookCover');
    const coverSvg = $('sidebarBookCoverFallback');
    if (coverImg && coverSvg) {
      if (d.cover_url) {
        coverImg.onerror = () => { coverImg.style.display = 'none'; coverSvg.style.display = 'block'; };
        coverImg.src = d.cover_url; coverImg.style.display = 'block'; coverSvg.style.display = 'none';
      } else {
        coverImg.style.display = 'none'; coverSvg.style.display = 'block';
      }
    }
  }

  let _suppressBlur = false;
  window.triggerMemberLookup = function (val) {
    _suppressBlur = true;
    memberInput.value = val;
    lookupMember(val);
    setTimeout(() => { _suppressBlur = false; }, 120);
  };
  window.triggerBookLookup = function (val) {
    _suppressBlur = true;
    bookInput.value = val;
    lookupBook(val);
    setTimeout(() => { _suppressBlur = false; }, 120);
  };
  window.suppressIssueBlur = function (flag) { _suppressBlur = flag; };

  if (memberInput) {
    memberInput.addEventListener('blur', () => {
      if (_suppressBlur) return;
      const val = memberInput.value.trim();
      if (val) lookupMember(val);
    });
    memberInput.addEventListener('keydown', e => {
      const suggestOpen = !document.getElementById('memberSuggest')?.classList.contains('is-hidden');
      if (e.key === 'Tab' && !suggestOpen && memberInput.value.trim()) lookupMember(memberInput.value);
      if (e.key === 'Enter' && !suggestOpen) {
        e.preventDefault();
        if (memberInput.value.trim()) { lookupMember(memberInput.value); bookInput?.focus(); }
      }
    });
    memberInput.addEventListener('input', () => {
      if (!memberInput.value.trim()) {
        memberValid = false;
        const hiddenMember = document.getElementById('id_member');
        if (hiddenMember) hiddenMember.value = '';
        clearField(memberRow, memberStatus, memberError);
        hideMemberPreview();
        syncSidebarMember(null);
      }
    });
  }

  if (bookInput) {
    bookInput.addEventListener('blur', () => {
      if (_suppressBlur) return;
      const val = bookInput.value.trim();
      if (val) lookupBook(val);
    });
    bookInput.addEventListener('keydown', e => {
      const suggestOpen = !document.getElementById('bookSuggest')?.classList.contains('is-hidden');
      if (e.key === 'Tab' && !suggestOpen && bookInput.value.trim()) lookupBook(bookInput.value);
      if (e.key === 'Enter' && !suggestOpen) {
        e.preventDefault();
        if (bookInput.value.trim()) lookupBook(bookInput.value);
      }
    });
    bookInput.addEventListener('input', () => {
      if (!bookInput.value.trim()) {
        bookValid = false;
        const hiddenBook = document.getElementById('id_book');
        const hiddenCopy = document.getElementById('id_book_copy');
        if (hiddenBook) hiddenBook.value = '';
        if (hiddenCopy) hiddenCopy.value = '';
        clearField(bookRow, bookStatus, bookError);
        hideBookPreview();
        syncSidebarBook(null);
      }
    });
  }

  const issueDateInput = document.getElementById('id_issue_date');
  const dueDateDisplay = document.getElementById('dueDateDisplay');
  const MONTHS = ['January','February','March','April','May','June','July','August','September','October','November','December'];
  function updateDueDate() {
    if (!issueDateInput || !dueDateDisplay) return;
    const raw = issueDateInput.value;
    if (!raw) return;
    const parts = raw.split('-').map(Number);
    if (parts.length !== 3 || parts.some(isNaN)) return;
    const d = new Date(parts[0], parts[1] - 1, parts[2]);
    const loanDays = window.LIBRARY_RULES?.defaultLoanDays ?? 14;
    if (loanDays < 1) {
      d.setMinutes(d.getMinutes() + Math.round(loanDays * 1440));
      dueDateDisplay.textContent = `${String(d.getDate()).padStart(2,'0')} ${MONTHS[d.getMonth()]} ${d.getFullYear()} (+${loanDays}d)`;
    } else {
      d.setDate(d.getDate() + Math.round(loanDays));
      dueDateDisplay.textContent = `${String(d.getDate()).padStart(2,'0')} ${MONTHS[d.getMonth()]} ${d.getFullYear()}`;
    }
  }
  if (issueDateInput) { issueDateInput.addEventListener('change', updateDueDate); updateDueDate(); }

  if (form) {
    form.addEventListener('submit', function (e) {
      const mVal = memberInput?.value.trim() ?? '';
      const bVal = bookInput?.value.trim() ?? '';
      const hiddenMember = document.getElementById('id_member')?.value.trim() ?? '';
      const hiddenCopy   = document.getElementById('id_book_copy')?.value.trim() ?? '';
      if (!mVal || !bVal) {
        e.preventDefault();
        if (!mVal) { setFieldState(memberRow, memberStatus, memberError, 'error', 'Member ID is required.'); memberInput.focus(); }
        if (!bVal) { setFieldState(bookRow, bookStatus, bookError, 'error', 'Book Copy ID is required.'); if (mVal) bookInput.focus(); }
        return;
      }
      if (!hiddenMember || !hiddenCopy) {
        e.preventDefault();
        if (!hiddenMember) {
          setFieldState(memberRow, memberStatus, memberError, 'error', 'Select a valid member from suggestions or verify the Member ID.');
          lookupMember(mVal);
          memberInput.focus();
        }
        if (!hiddenCopy) {
          setFieldState(bookRow, bookStatus, bookError, 'error', 'Select a valid book copy from suggestions or verify the Copy ID.');
          lookupBook(bVal);
          if (hiddenMember) bookInput.focus();
        }
        return;
      }
      if (submitBtn) { submitBtn.disabled = true; submitBtn.classList.add('is-loading'); }
    });
  }

  document.addEventListener('DOMContentLoaded', () => {
    if (memberInput && memberInput.value.trim()) lookupMember(memberInput.value);
    if (bookInput   && bookInput.value.trim())   lookupBook(bookInput.value);
  });
})();

(function () {
  'use strict';

  function escHtml(s) {
    return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }
  function highlightMatch(text, query) {
    if (!query) return escHtml(text);
    const re = new RegExp(`(${query.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')})`, 'ig');
    return escHtml(text).replace(re, '<span class="suggest-match">$1</span>');
  }
  function debounce(fn, delay) {
    let t;
    return function (...a) { clearTimeout(t); t = setTimeout(() => fn.apply(this, a), delay); };
  }

  function createSuggest({ input, dropdown, fetchUrl, queryParam, renderItem, onSelect }) {
    if (!input || !dropdown) return;
    let items = [];
    let activeIdx = -1;
    let abortCtrl = null;
    let open = false;

    const show = () => { dropdown.classList.remove('is-hidden'); open = true; };
    const hide = () => { dropdown.classList.add('is-hidden'); dropdown.innerHTML = ''; items = []; activeIdx = -1; open = false; };
    const setLoading = () => {
      dropdown.innerHTML = `<div class="suggest-loading"><div class="suggest-spinner"></div><span>Searching…</span></div>`;
      show();
    };
    const setActive = idx => {
      const els = dropdown.querySelectorAll('.suggest-item');
      els.forEach(el => el.classList.remove('is-active'));
      activeIdx = idx;
      if (idx >= 0 && idx < els.length) {
        els[idx].classList.add('is-active');
        els[idx].scrollIntoView({ block: 'nearest' });
      }
    };
    const pick = idx => {
      if (idx < 0 || idx >= items.length) return;
      const item = items[idx];
      hide();
      onSelect(item);
    };

    function renderList(results, query) {
      items = results;
      activeIdx = -1;
      if (!results.length) {
        dropdown.innerHTML = `<div class="suggest-empty">No matching records for "<strong>${escHtml(query)}</strong>"</div>`;
        show();
        return;
      }
      dropdown.innerHTML = '';
      results.forEach((item, i) => {
        const div = document.createElement('div');
        div.className = 'suggest-item';
        div.setAttribute('role', 'option');
        div.innerHTML = renderItem(item, query);
        div.addEventListener('mousedown', e => {
          e.preventDefault();
          window.suppressIssueBlur?.(true);
        });
        div.addEventListener('click', () => pick(i));
        div.addEventListener('mouseenter', () => setActive(i));
        dropdown.appendChild(div);
      });
      show();
    }

    const doSearch = debounce(async val => {
      const q = val.trim();
      if (!q) { hide(); return; }
      if (abortCtrl) abortCtrl.abort();
      abortCtrl = new AbortController();
      setLoading();
      try {
        const sep = fetchUrl.includes('?') ? '&' : '?';
        const res = await fetch(`${fetchUrl}${sep}${queryParam}=${encodeURIComponent(q)}`, { signal: abortCtrl.signal });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        renderList(data.results || [], q);
      } catch (err) {
        if (err.name === 'AbortError') return;
        hide();
      }
    }, 220);

    input.addEventListener('input', () => doSearch(input.value));
    input.addEventListener('keydown', e => {
      if (!open) return;
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        setActive(activeIdx < items.length - 1 ? activeIdx + 1 : 0);
      } else if (e.key === 'ArrowUp') {
        e.preventDefault();
        setActive(activeIdx > 0 ? activeIdx - 1 : items.length - 1);
      } else if (e.key === 'Enter' && activeIdx >= 0) {
        e.preventDefault();
        e.stopImmediatePropagation();
        pick(activeIdx);
      } else if (e.key === 'Escape') {
        e.preventDefault();
        hide();
      }
    });
    document.addEventListener('click', e => {
      if (!input.contains(e.target) && !dropdown.contains(e.target)) hide();
    });
    input.addEventListener('blur', () => {
      setTimeout(() => { if (!dropdown.matches(':hover')) hide(); }, 160);
    });
  }

  function extractScannedId(rawValue, preferredKeys) {
    let val = String(rawValue || '').trim();
    if (!val) return '';
    if (val.startsWith('{')) {
      try {
        const obj = JSON.parse(val);
        for (const k of (preferredKeys || [])) {
          if (obj && obj[k]) {
            val = String(obj[k]).trim();
            break;
          }
        }
      } catch (_e) {}
    } else if (val.includes('://') || val.startsWith('/')) {
      try {
        const u = new URL(val, window.location.origin);
        for (const k of (preferredKeys || [])) {
          const qp = u.searchParams.get(k);
          if (qp) { val = qp.trim(); break; }
        }
        if (val.includes('://') || val.startsWith('/')) {
          const segs = u.pathname.split('/').filter(Boolean);
          if (segs.length) val = segs[segs.length - 1].trim();
        }
      } catch (_e) {}
    }
    return val.replace(/\s+/g, '').toUpperCase();
  }

  function _init() {
    createSuggest({
      input:      document.getElementById('memberIdInput'),
      dropdown:   document.getElementById('memberSuggest'),
      fetchUrl:   window.MEMBER_SEARCH_URL || window.MEMBER_SUGGESTIONS_URL,
      queryParam: 'q',
      renderItem(m, q) {
        const initial    = (m.name || '?')[0].toUpperCase();
        const badgeClass = m.slots > 0 ? 'suggest-item__badge--ok'
                         : m.slots === 0 ? 'suggest-item__badge--full'
                         : '';
        const slotsText  = m.slots === -1 ? '∞ slots'
                         : m.slots === 0  ? 'Limit reached'
                         : `${m.slots} left`;
        const avatarHtml = m.photo_url
          ? `<div class="suggest-item__avatar" style="overflow:hidden;position:relative;">
               <img src="${escHtml(m.photo_url)}" alt="${escHtml(m.name)}"
                    style="width:100%;height:100%;object-fit:cover;border-radius:50%;display:block;"
                    onerror="this.style.display='none';this.nextElementSibling.style.display='flex';">
               <span style="display:none;width:100%;height:100%;align-items:center;justify-content:center;">${escHtml(initial)}</span>
             </div>`
          : `<div class="suggest-item__avatar">${escHtml(initial)}</div>`;
        return `
          ${avatarHtml}
          <div class="suggest-item__body">
            <span class="suggest-item__name">${highlightMatch(m.name, q)}</span>
            <span class="suggest-item__meta">${highlightMatch(m.member_id, q)}${m.role ? ' · ' + escHtml(m.role) : ''}${m.department ? ' · ' + escHtml(m.department) : ''}</span>
          </div>
          <span class="suggest-item__badge ${badgeClass}">${escHtml(slotsText)}</span>`;
      },
      onSelect(m) {
        window.triggerMemberLookup?.(m.member_id);
        document.getElementById('bookCopyIdInput')?.focus();
      },
    });

    createSuggest({
      input:      document.getElementById('bookCopyIdInput'),
      dropdown:   document.getElementById('bookSuggest'),
      fetchUrl:   window.BOOK_SEARCH_URL,
      queryParam: 'q',
      renderItem(b, q) {
        const badgeClass = b.available > 0 ? 'suggest-item__badge--ok' : 'suggest-item__badge--full';
        const availText  = b.available > 0 ? `${b.available} avail` : 'Unavailable';
        const thumbHtml  = b.cover_url
          ? `<div class="suggest-item__book-icon" style="overflow:hidden;padding:0;background:#f1f5f9;">
               <img src="${escHtml(b.cover_url)}" alt="${escHtml(b.title)}"
                    style="width:100%;height:100%;object-fit:cover;border-radius:4px;display:block;"
                    onerror="this.style.display='none';this.nextElementSibling.style.display='block';">
               <svg style="display:none;width:18px;height:18px;" viewBox="0 0 24 28" fill="none"><rect x="1" y="1" width="22" height="26" rx="2" stroke="currentColor" stroke-width="1.5"/><path d="M6 9h12M6 14h12M6 19h8" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>
             </div>`
          : `<div class="suggest-item__book-icon">
               <svg viewBox="0 0 24 28" fill="none"><rect x="1" y="1" width="22" height="26" rx="2" stroke="currentColor" stroke-width="1.5"/><path d="M6 9h12M6 14h12M6 19h8" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>
             </div>`;
        return `
          ${thumbHtml}
          <div class="suggest-item__body">
            <span class="suggest-item__name">${highlightMatch(b.title, q)}</span>
            <span class="suggest-item__meta">${highlightMatch(b.copy_id, q)} · Copy #${escHtml(b.copy_number)} · ${escHtml(b.author)}${b.shelf ? ' · Shelf ' + escHtml(b.shelf) : ''}</span>
          </div>
          <span class="suggest-item__badge ${badgeClass}">${escHtml(availText)}</span>`;
      },
      onSelect(b) {
        window.triggerBookLookup?.(b.copy_id);
      },
    });

    const scanMemberBtn = document.getElementById('scanMemberQrBtn');
    const scanBookBtn   = document.getElementById('scanBookQrBtn');
    const memberInputEl = document.getElementById('memberIdInput');
    const bookInputEl   = document.getElementById('bookCopyIdInput');

    scanMemberBtn?.addEventListener('click', () => {
      if (typeof window.openBarcodeCameraScanner !== 'function') return;
      window.openBarcodeCameraScanner({
        title: 'Scan Member ID QR / Barcode',
        formats: ['qr_code', 'code_128', 'code_39', 'ean_13', 'ean_8'],
        onDetected(rawCode) {
          const parsedId = extractScannedId(rawCode, ['member_id', 'code', 'id']);
          if (!parsedId || !memberInputEl) return;
          memberInputEl.value = parsedId;
          window.triggerMemberLookup?.(parsedId);
        },
      });
    });

    scanBookBtn?.addEventListener('click', () => {
      if (typeof window.openBarcodeCameraScanner !== 'function') return;
      window.openBarcodeCameraScanner({
        title: 'Scan Book Copy QR / Barcode',
        formats: ['qr_code', 'code_128', 'code_39', 'ean_13', 'ean_8'],
        onDetected(rawCode) {
          const parsedId = extractScannedId(rawCode, ['copy_id', 'accession_number', 'code', 'id']);
          if (!parsedId || !bookInputEl) return;
          bookInputEl.value = parsedId;
          window.triggerBookLookup?.(parsedId);
        },
      });
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', _init);
  } else {
    _init();
  }
})();
