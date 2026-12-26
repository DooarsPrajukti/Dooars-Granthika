// ============================================================
// dashboard_base.js - Base Dashboard JavaScript
// Sidebar navigation, mobile menu, and common functionality
// ============================================================

document.addEventListener('DOMContentLoaded', function() {

  // ═══════════════════════════════════════════════
  // 0. DESKTOP SIDEBAR COLLAPSE TOGGLE
  // ═══════════════════════════════════════════════

  const collapseBtn = document.getElementById('sidebarCollapseBtn');
  const sidebarEl   = document.querySelector('.sidebar');
  const COLLAPSED_KEY = 'sidebar_collapsed';

  function setSidebarCollapsed(collapsed) {
    if (!sidebarEl) return;
    if (collapsed) {
      sidebarEl.classList.add('collapsed');
      document.body.classList.add('sidebar-collapsed-desktop');
      localStorage.setItem(COLLAPSED_KEY, '1');
    } else {
      sidebarEl.classList.remove('collapsed');
      document.body.classList.remove('sidebar-collapsed-desktop');
      localStorage.removeItem(COLLAPSED_KEY);
    }
  }

  // Restore state from last visit (desktop only)
  // Apply instantly (no transition flash) by briefly disabling transitions
  if (window.innerWidth > 968 && localStorage.getItem(COLLAPSED_KEY) === '1') {
    if (sidebarEl) sidebarEl.classList.add('no-transition');
    const mc = document.querySelector('.main-content');
    if (mc) mc.classList.add('no-transition');
    setSidebarCollapsed(true);
    // Re-enable transitions on next frame
    requestAnimationFrame(() => {
      if (sidebarEl) sidebarEl.classList.remove('no-transition');
      if (mc) mc.classList.remove('no-transition');
    });
  }

  if (collapseBtn) {
    collapseBtn.addEventListener('click', function (e) {
      e.stopPropagation();
      if (window.innerWidth > 968) {
        const isCollapsed = sidebarEl && sidebarEl.classList.contains('collapsed');
        setSidebarCollapsed(!isCollapsed);
      } else if (sidebarEl && sidebarEl.classList.contains('open')) {
        closeSidebar();
      } else {
        openSidebar();
      }
    });
  }

  // Global Topbar Search Scope + Clear
  const globalSearchForm = document.getElementById('dgGlobalSearchForm');
  const globalSearchInput = document.getElementById('globalSearch');
  const globalSearchScope = document.getElementById('dgGlobalSearchTarget');
  const globalSearchClear = document.getElementById('searchClear');

  if (globalSearchScope && globalSearchForm) {
    const path = window.location.pathname;
    if (path.startsWith('/members/')) {
      globalSearchScope.selectedIndex = 1;
    } else if (path.startsWith('/transactions/')) {
      globalSearchScope.selectedIndex = 2;
    }
    globalSearchForm.setAttribute('action', globalSearchScope.value);
    globalSearchScope.addEventListener('change', function () {
      globalSearchForm.setAttribute('action', globalSearchScope.value);
    });
  }

  if (globalSearchInput && globalSearchClear) {
    const syncClearBtn = () => {
      globalSearchClear.hidden = !globalSearchInput.value.trim();
    };
    syncClearBtn();
    globalSearchInput.addEventListener('input', syncClearBtn);
    globalSearchClear.addEventListener('click', function () {
      globalSearchInput.value = '';
      syncClearBtn();
      globalSearchInput.focus();
    });
  }

  // Global Topbar Profile Menu Dropdown
  const profileBtn = document.getElementById('dgProfileMenuBtn');
  const profileDropdown = document.getElementById('dgProfileDropdown');
  if (profileBtn && profileDropdown) {
    profileBtn.addEventListener('click', function (e) {
      e.stopPropagation();
      const willOpen = profileDropdown.hidden;
      profileDropdown.hidden = !willOpen;
      profileBtn.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
    });
    document.addEventListener('click', function (e) {
      if (!profileDropdown.hidden && !profileDropdown.contains(e.target) && e.target !== profileBtn) {
        profileDropdown.hidden = true;
        profileBtn.setAttribute('aria-expanded', 'false');
      }
    });
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && !profileDropdown.hidden) {
        profileDropdown.hidden = true;
        profileBtn.setAttribute('aria-expanded', 'false');
      }
    });
  }

  // ═══════════════════════════════════════════════
  // 2. ACTIVE NAV ITEM HIGHLIGHTING & COLLAPSIBLE SUBMENUS
  // ═══════════════════════════════════════════════

  const navItems = document.querySelectorAll('.sidebar-nav .nav-item');
  const hasActiveNav = Array.from(navItems).some(item => item.classList.contains('active'));
  if (!hasActiveNav) {
    const currentPath = window.location.pathname;
    let bestMatch = null;
    navItems.forEach(item => {
      const href = item.getAttribute('href');
      if (href && href !== '/' && currentPath.startsWith(href)) {
        if (!bestMatch || href.length > (bestMatch.getAttribute('href') || '').length) {
          bestMatch = item;
        }
      }
    });
    if (bestMatch) {
      bestMatch.classList.add('active');
    }
  }

  document.querySelectorAll('[data-submenu-toggle]').forEach(function (toggleBtn) {
    const targetId = toggleBtn.getAttribute('data-submenu-toggle');
    const submenu = targetId ? document.getElementById(targetId) : null;
    const group = toggleBtn.closest('.nav-group');
    if (!submenu) return;

    const currentPath = window.location.pathname;
    const currentFull = window.location.pathname + window.location.search;
    const groupLink = group ? group.querySelector('.nav-group__link') : null;
    const rootHref = groupLink ? (groupLink.getAttribute('href') || '') : '';
    const prefixes = (group && group.getAttribute('data-nav-prefixes') || '')
      .split(',')
      .map(function (p) { return p.trim(); })
      .filter(Boolean);

    let hasActiveChild = false;
    submenu.querySelectorAll('.nav-subitem').forEach(function (subLink) {
      const rawHref = subLink.getAttribute('href') || '';
      if (!rawHref) return;
      const hasQuery = rawHref.indexOf('?') !== -1;
      const isMatch = hasQuery
        ? currentFull === rawHref
        : (!window.location.search && currentPath === rawHref) ||
          (currentPath === rawHref) ||
          (rawHref !== rootHref && rawHref.length > 1 && currentPath.startsWith(rawHref + '/'));
      if (isMatch) {
        subLink.classList.add('active');
        hasActiveChild = true;
      }
    });

    const matchesPrefix = prefixes.some(function (prefix) {
      return currentPath.startsWith(prefix);
    });
    const hasActiveParent = Boolean(groupLink && groupLink.classList.contains('active'));

    if (hasActiveChild || hasActiveParent || matchesPrefix) {
      submenu.hidden = false;
      if (group) group.classList.add('is-open');
      toggleBtn.setAttribute('aria-expanded', 'true');
    }

    toggleBtn.addEventListener('click', function (e) {
      e.preventDefault();
      e.stopPropagation();
      const willOpen = submenu.hidden;
      submenu.hidden = !willOpen;
      if (group) group.classList.toggle('is-open', willOpen);
      toggleBtn.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
    });
  });

  // Reset collapse state on resize to mobile
  window.addEventListener('resize', function () {
    if (window.innerWidth <= 968 && sidebarEl) {
      sidebarEl.classList.remove('collapsed');
      document.body.classList.remove('sidebar-collapsed-desktop');
    }
  });


  
  const sidebar = document.querySelector('.sidebar');
  const hamburgerBtn = document.getElementById('hamburgerBtn');
  const sidebarOpenTrigger = document.getElementById('sidebarOpenTrigger');
  const sidebarOverlay = document.getElementById('sidebarOverlay');
  const body = document.body;
  
  // Function to open sidebar
  function openSidebar() {
    if (sidebar) {
      sidebar.classList.add('open');
      body.classList.remove('sidebar-closed');
    }
    if (sidebarOverlay) {
      sidebarOverlay.classList.add('visible');
    }
    if (hamburgerBtn) {
      hamburgerBtn.innerHTML = '<i class="fas fa-times"></i>';
    }
  }
  
  // Function to close sidebar
  function closeSidebar() {
    if (sidebar) {
      sidebar.classList.remove('open');
      body.classList.add('sidebar-closed');
    }
    if (sidebarOverlay) {
      sidebarOverlay.classList.remove('visible');
    }
    if (hamburgerBtn) {
      hamburgerBtn.innerHTML = '<i class="fas fa-bars"></i>';
    }
  }
  
  // Toggle sidebar from hamburger button (inside sidebar)
  if (hamburgerBtn) {
    hamburgerBtn.addEventListener('click', function(e) {
      e.stopPropagation();
      closeSidebar();
    });
  }
  
  // Open sidebar from fixed trigger button (mobile only)
  if (sidebarOpenTrigger) {
    sidebarOpenTrigger.addEventListener('click', function(e) {
      e.stopPropagation();
      openSidebar();
    });
  }
  
  // Close sidebar when clicking overlay
  if (sidebarOverlay) {
    sidebarOverlay.addEventListener('click', closeSidebar);
  }
  
  // Close sidebar when clicking nav links (mobile)
  document.querySelectorAll('.sidebar-nav .nav-item, .sidebar-nav .nav-subitem').forEach(item => {
    item.addEventListener('click', function() {
      if (window.innerWidth <= 968) {
        setTimeout(closeSidebar, 150);
      }
    });
  });
  
  // Initialize sidebar state based on screen size
  function initializeSidebarState() {
    if (window.innerWidth <= 968) {
      body.classList.add('sidebar-closed');
      closeSidebar();
    } else {
      body.classList.remove('sidebar-closed');
      if (sidebar) {
        sidebar.classList.remove('open');
      }
      if (sidebarOverlay) {
        sidebarOverlay.classList.remove('visible');
      }
    }
  }
  
  // Initialize on load
  initializeSidebarState();
  
  // Handle window resize
  let resizeTimer;
  window.addEventListener('resize', function() {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(initializeSidebarState, 250);
  });

  // Messages and #siteNotifBar dismissal are handled centrally in notifications.js.

  // ═══════════════════════════════════════════════
  // 3. OPTIONAL SCROLL TO TOP (guarded safely)
  // ═══════════════════════════════════════════════

  const scrollTopBtn = document.getElementById('scrollTopBtn');
  if (scrollTopBtn) {
    function toggleScrollTopButton() {
      if (window.pageYOffset > 300) {
        scrollTopBtn.classList.add('visible');
      } else {
        scrollTopBtn.classList.remove('visible');
      }
    }

    scrollTopBtn.addEventListener('click', function() {
      window.scrollTo({
        top: 0,
        behavior: 'smooth'
      });
    });

    window.addEventListener('scroll', toggleScrollTopButton);
    toggleScrollTopButton();
  }

  // ═══════════════════════════════════════════════
  // 6. LOADING ANIMATION FOR LINKS
  // ═══════════════════════════════════════════════
  
  const links = document.querySelectorAll('a:not([target="_blank"])');
  
  links.forEach(link => {
    link.addEventListener('click', function(e) {
      // Only for internal links
      const href = this.getAttribute('href');
      if (href && !href.startsWith('#') && !href.startsWith('javascript:')) {
        // Add loading class to body
        document.body.classList.add('page-loading');
      }
    });
  });

  // ═══════════════════════════════════════════════
  // 7. LAZY LOADING IMAGES
  // ═══════════════════════════════════════════════
  
  const lazyImages = document.querySelectorAll('img[data-src]');
  
  if ('IntersectionObserver' in window) {
    const imageObserver = new IntersectionObserver((entries, observer) => {
      entries.forEach(entry => {
        if (entry.isIntersecting) {
          const img = entry.target;
          img.src = img.dataset.src;
          img.removeAttribute('data-src');
          img.classList.add('loaded');
          observer.unobserve(img);
        }
      });
    });
    
    lazyImages.forEach(img => imageObserver.observe(img));
  } else {
    // Fallback for browsers that don't support IntersectionObserver
    lazyImages.forEach(img => {
      img.src = img.dataset.src;
      img.removeAttribute('data-src');
    });
  }

  // ═══════════════════════════════════════════════
  // 8. KEYBOARD SHORTCUTS
  // ═══════════════════════════════════════════════
  
  document.addEventListener('keydown', function(e) {
    // ESC to close sidebar on mobile
    if (e.key === 'Escape' && sidebar && sidebar.classList.contains('open')) {
      closeSidebar();
    }
    
    // Alt + M to toggle sidebar on mobile
    if (e.altKey && e.key === 'm') {
      e.preventDefault();
      if (window.innerWidth <= 968) {
        if (sidebar.classList.contains('open')) {
          closeSidebar();
        } else {
          openSidebar();
        }
      }
    }
  });

  // ═══════════════════════════════════════════════
  // 9. TOOLTIPS (Optional Enhancement)
  // ═══════════════════════════════════════════════
  
  const tooltipElements = document.querySelectorAll('[data-tooltip]');
  
  tooltipElements.forEach(element => {
    element.addEventListener('mouseenter', function(e) {
      const tooltipText = this.getAttribute('data-tooltip');
      
      const tooltip = document.createElement('div');
      tooltip.className = 'tooltip';
      tooltip.textContent = tooltipText;
      document.body.appendChild(tooltip);
      
      const rect = this.getBoundingClientRect();
      tooltip.style.cssText = `
        position: fixed;
        top: ${rect.top - tooltip.offsetHeight - 8}px;
        left: ${rect.left + (rect.width / 2) - (tooltip.offsetWidth / 2)}px;
        background: rgba(10, 22, 40, 0.95);
        color: white;
        padding: 8px 12px;
        border-radius: 6px;
        font-size: 13px;
        font-weight: 500;
        z-index: 1000;
        pointer-events: none;
        white-space: nowrap;
        animation: fadeIn 0.2s ease-out;
      `;
      
      this._tooltip = tooltip;
    });
    
    element.addEventListener('mouseleave', function() {
      if (this._tooltip) {
        this._tooltip.remove();
        this._tooltip = null;
      }
    });
  });

  // ═══════════════════════════════════════════════
  // 10. FORM VALIDATION ENHANCEMENT
  // ═══════════════════════════════════════════════
  
  const forms = document.querySelectorAll('form[data-validate]');
  
  forms.forEach(form => {
    form.addEventListener('submit', function(e) {
      const requiredFields = form.querySelectorAll('[required]');
      let isValid = true;
      
      requiredFields.forEach(field => {
        if (!field.value.trim()) {
          isValid = false;
          field.classList.add('error');
          
          // Remove error class on input
          field.addEventListener('input', function() {
            this.classList.remove('error');
          }, { once: true });
        }
      });
      
      if (!isValid) {
        e.preventDefault();
        window.showToast?.('Please fill in all required fields', 'error');
      }
    });
  });

  // ═══════════════════════════════════════════════
  // 11. COPY TO CLIPBOARD FUNCTIONALITY
  // ═══════════════════════════════════════════════
  
  const copyButtons = document.querySelectorAll('[data-copy]');
  
  copyButtons.forEach(button => {
    button.addEventListener('click', function() {
      const textToCopy = this.getAttribute('data-copy');
      
      navigator.clipboard.writeText(textToCopy).then(() => {
        // Show success feedback
        const originalText = this.textContent;
        this.textContent = 'Copied!';
        this.classList.add('success');
        
        setTimeout(() => {
          this.textContent = originalText;
          this.classList.remove('success');
        }, 2000);
      }).catch(err => {
        console.error('Failed to copy:', err);
      });
    });
  });

  // ═══════════════════════════════════════════════
  // 12. DETECT SLOW CONNECTION
  // ═══════════════════════════════════════════════
  
  if ('connection' in navigator) {
    const connection = navigator.connection;
    
    if (connection && connection.effectiveType) {
      if (connection.effectiveType === 'slow-2g' || connection.effectiveType === '2g') {
        console.warn('Slow connection detected - consider reducing image quality');
        window.showToast?.('Slow connection detected. Loading may take longer.', 'warning');
      }
    }
  }

  // ═══════════════════════════════════════════════
  // INITIALIZATION COMPLETE
  // ═══════════════════════════════════════════════
  
  console.log('✓ Dashboard base initialized');
  console.log('✓ Sidebar navigation ready');
  console.log('✓ Common features enabled');
  
});

// ═══════════════════════════════════════════════
// GLOBAL UTILITY FUNCTIONS
// ═══════════════════════════════════════════════

// Show loading spinner
window.showLoading = function() {
  const loader = document.createElement('div');
  loader.id = 'globalLoader';
  loader.innerHTML = `
    <div style="
      position: fixed;
      top: 0;
      left: 0;
      right: 0;
      bottom: 0;
      background: rgba(255, 255, 255, 0.9);
      display: flex;
      align-items: center;
      justify-content: center;
      z-index: 9999;
      backdrop-filter: blur(4px);
    ">
      <div style="
        width: 48px;
        height: 48px;
        border: 4px solid #e2e8f0;
        border-top-color: #1a6fd4;
        border-radius: 50%;
        animation: spin 0.8s linear infinite;
      "></div>
    </div>
  `;
  document.body.appendChild(loader);
  
  // Add spin animation if not exists
  if (!document.getElementById('spinAnimation')) {
    const style = document.createElement('style');
    style.id = 'spinAnimation';
    style.textContent = `
      @keyframes spin {
        to { transform: rotate(360deg); }
      }
    `;
    document.head.appendChild(style);
  }
};

// Hide loading spinner
window.hideLoading = function() {
  const loader = document.getElementById('globalLoader');
  if (loader) {
    loader.remove();
  }
};

// Show toast notification
window.showToast = function(message, type = 'info') {
  const toast = document.createElement('div');
  toast.className = `message message--${type}`;

  const iconEl = document.createElement('i');
  iconEl.className = `fas fa-${type === 'success' ? 'check-circle' : type === 'error' ? 'exclamation-circle' : 'info-circle'}`;
  iconEl.setAttribute('aria-hidden', 'true');

  const msgEl = document.createElement('span');
  msgEl.className = 'message-text';
  msgEl.textContent = String(message ?? '');

  const closeEl = document.createElement('button');
  closeEl.type = 'button';
  closeEl.className = 'message-close';
  closeEl.setAttribute('aria-label', 'Close notification');
  const closeIcon = document.createElement('i');
  closeIcon.className = 'fas fa-times';
  closeIcon.setAttribute('aria-hidden', 'true');
  closeEl.appendChild(closeIcon);
  closeEl.addEventListener('click', () => toast.remove());

  toast.append(iconEl, msgEl, closeEl);
  
  let container = document.querySelector('.messages-container');
  
  if (!container) {
    container = document.createElement('div');
    container.className = 'messages-container';
    const contentArea = document.querySelector('.content-area') || document.body;
    contentArea.insertBefore(container, contentArea.firstChild);
  }
  
  container.appendChild(toast);
  
  // Auto-remove after 5 seconds
  setTimeout(() => {
    toast.style.animation = 'slideOutRight 0.3s ease-out';
    setTimeout(() => {
      toast.remove();
    }, 300);
  }, 5000);
};