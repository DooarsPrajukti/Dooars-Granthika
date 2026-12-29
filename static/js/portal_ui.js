(function () {
  "use strict";

  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll(".portal-content .alert[data-auto-dismiss]").forEach(function (alertEl) {
      var ms = parseInt(alertEl.dataset.autoDismiss || "4000", 10);
      var closeBtn = alertEl.querySelector(".dg-portal-alert-close");
      var dismissed = false;

      function dismissAlert() {
        if (dismissed) return;
        dismissed = true;
        alertEl.classList.add("is-dismissing");
        setTimeout(function () {
          if (alertEl.parentNode) alertEl.parentNode.removeChild(alertEl);
        }, 260);
      }

      if (closeBtn) {
        closeBtn.addEventListener("click", dismissAlert);
      }
      if (ms > 0) {
        setTimeout(dismissAlert, ms);
      }
    });

    var menuButton = document.getElementById("portalMenuToggle");
    var sidebar = document.getElementById("portalSidebar");
    var overlay = document.getElementById("portalSidebarOverlay");
    var mobileQuery = window.matchMedia("(max-width: 900px)");

    if (menuButton && sidebar && overlay) {
      function closeSidebar(restoreFocus) {
        sidebar.classList.remove("is-open");
        overlay.classList.remove("is-visible");
        overlay.hidden = true;
        document.body.classList.remove("portal-menu-open");
        menuButton.setAttribute("aria-expanded", "false");
        menuButton.setAttribute("aria-label", "Open navigation");
        sidebar.setAttribute("aria-hidden", mobileQuery.matches ? "true" : "false");
        if (restoreFocus) menuButton.focus();
      }

      function openSidebar() {
        sidebar.classList.add("is-open");
        overlay.hidden = false;
        overlay.classList.add("is-visible");
        document.body.classList.add("portal-menu-open");
        menuButton.setAttribute("aria-expanded", "true");
        menuButton.setAttribute("aria-label", "Close navigation");
        sidebar.setAttribute("aria-hidden", "false");
      }

      menuButton.addEventListener("click", function () {
        if (sidebar.classList.contains("is-open")) closeSidebar(false);
        else openSidebar();
      });

      overlay.addEventListener("click", function () {
        closeSidebar(true);
      });

      sidebar.addEventListener("click", function (event) {
        if (event.target.closest("a, .portal-nav-logout")) closeSidebar(false);
      });

      function syncSidebarToViewport() {
        if (!mobileQuery.matches) closeSidebar(false);
        else sidebar.setAttribute("aria-hidden", sidebar.classList.contains("is-open") ? "false" : "true");
      }

      if (mobileQuery.addEventListener) mobileQuery.addEventListener("change", syncSidebarToViewport);
      else mobileQuery.addListener(syncSidebarToViewport);
      syncSidebarToViewport();
    }

    var profileMenu = document.getElementById("dgProfileMenu");
    var profileBtn = document.getElementById("dgProfileMenuBtn");
    var profileDropdown = document.getElementById("dgProfileDropdown");
    var bellButton = document.getElementById("portalNotifBell");
    var dropdown = document.getElementById("portalNotifDropdown");
    var notificationWrapper = document.getElementById("portalNotifWrapper");

    function closeProfileDropdown() {
      if (!profileBtn || !profileDropdown) return;
      profileDropdown.hidden = true;
      profileBtn.setAttribute("aria-expanded", "false");
    }

    if (profileMenu && profileBtn && profileDropdown) {
      profileBtn.addEventListener("click", function (event) {
        event.stopPropagation();
        var willOpen = profileDropdown.hidden;
        if (willOpen && dropdown && bellButton) {
          dropdown.classList.remove("is-open");
          bellButton.setAttribute("aria-expanded", "false");
        }
        profileDropdown.hidden = !willOpen;
        profileBtn.setAttribute("aria-expanded", willOpen ? "true" : "false");
      });

      document.addEventListener("click", function (event) {
        if (!profileMenu.contains(event.target)) {
          closeProfileDropdown();
        }
      });

      document.addEventListener("keydown", function (event) {
        if (event.key === "Escape") {
          closeProfileDropdown();
        }
      });
    }

    if (!bellButton || !dropdown || !notificationWrapper) return;

    var seenRequests = new Set();

    function markVisibleNotificationsSeen() {
      var seenUrl = notificationWrapper.getAttribute("data-seen-url");
      var items = Array.from(dropdown.querySelectorAll('[data-unread="true"][data-notification-id]'));
      var csrfField = dropdown.querySelector('input[name="csrfmiddlewaretoken"]');
      if (!seenUrl || !items.length || !csrfField) return;

      var pendingItems = items.filter(function (item) {
        var id = item.getAttribute("data-notification-id");
        if (seenRequests.has(id)) return false;
        seenRequests.add(id);
        return true;
      });
      if (!pendingItems.length) return;

      Promise.all(pendingItems.map(function (item) {
        var id = item.getAttribute("data-notification-id");
        var body = new URLSearchParams();
        body.set("notification_id", id);

        return fetch(seenUrl, {
          method: "POST",
          credentials: "same-origin",
          headers: {
            "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
            "X-CSRFToken": csrfField.value,
            "X-Requested-With": "XMLHttpRequest"
          },
          body: body.toString(),
          cache: "no-store"
        }).then(function (response) {
          if (!response.ok) return false;
          item.removeAttribute("data-unread");
          item.classList.remove("notif-dropdown__item--unread");
          var dot = item.querySelector(".notif-dropdown__dot");
          if (dot) dot.classList.add("notif-dropdown__dot--read");
          return true;
        }).catch(function () {
          return false;
        }).finally(function () {
          seenRequests.delete(id);
        });
      })).then(function (results) {
        if (results.some(Boolean)) {
          window.dispatchEvent(new CustomEvent("dg:live-update", {
            detail: { resource: "notifications", action: "status_changed" }
          }));
        }
      });
    }

    function positionDropdown() {
      if (window.innerWidth <= 640) {
        var rect = bellButton.getBoundingClientRect();
        var maxTop = Math.max(8, window.innerHeight - 170);
        dropdown.style.top = Math.max(8, Math.min(rect.bottom + 8, maxTop)) + "px";
      } else {
        dropdown.style.top = "";
      }
    }

    bellButton.addEventListener("click", function (event) {
      event.stopPropagation();
      closeProfileDropdown();
      positionDropdown();
      var isOpen = dropdown.classList.toggle("is-open");
      bellButton.setAttribute("aria-expanded", isOpen ? "true" : "false");
      if (isOpen) markVisibleNotificationsSeen();
    });

    window.addEventListener("resize", function () {
      if (dropdown.classList.contains("is-open")) positionDropdown();
    });

    document.addEventListener("click", function (event) {
      if (!notificationWrapper.contains(event.target)) {
        dropdown.classList.remove("is-open");
        bellButton.setAttribute("aria-expanded", "false");
      }
    });

    document.addEventListener("keydown", function (event) {
      if (event.key !== "Escape") return;
      dropdown.classList.remove("is-open");
      bellButton.setAttribute("aria-expanded", "false");
      if (sidebar && sidebar.classList.contains("is-open") && menuButton) menuButton.click();
    });

    var liveNotifications = document.getElementById("dg-portal-notifications-live");
    if (liveNotifications && window.MutationObserver) {
      var observer = new MutationObserver(function () {
        if (dropdown.classList.contains("is-open")) markVisibleNotificationsSeen();
      });
      observer.observe(liveNotifications, { childList: true, subtree: true });
    }
  });
})();
