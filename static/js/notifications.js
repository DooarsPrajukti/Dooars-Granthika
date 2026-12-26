/* Notification banner, bell dropdown & message toast helpers */
(function () {
  var DISMISS_STORAGE_PREFIX = "dg_notif_dismissed_";

  function syncNotifBarHeight(bar) {
    if (!bar || bar.classList.contains("is-dismissed") || !bar.parentElement) {
      document.documentElement.style.setProperty("--notif-bar-height", "0px");
      return;
    }
    var h = Math.ceil(bar.getBoundingClientRect().height || 44);
    document.documentElement.style.setProperty("--notif-bar-height", h + "px");
  }

  function dismissMessage(el) {
    if (!el || !el.parentElement || el.dataset.dismissing === "1") return;
    el.dataset.dismissing = "1";
    el.style.animation = "slideOutRight 0.25s ease-out forwards";
    setTimeout(function () {
      if (el.parentElement) el.remove();
    }, 260);
  }

  function getCookie(name) {
    var match = document.cookie.match(new RegExp("(?:^|;\\s*)" + name + "=([^;]+)"));
    return match ? decodeURIComponent(match[1]) : "";
  }

  function markSeenById(seenUrl, notifId) {
    if (!seenUrl || !notifId) return;
    var csrf = getCookie("csrftoken");
    if (!csrf) return;
    var body = new URLSearchParams();
    body.set("notification_id", String(notifId));
    fetch(seenUrl, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
        "X-CSRFToken": csrf,
        "X-Requested-With": "XMLHttpRequest"
      },
      body: body.toString(),
      cache: "no-store"
    }).then(function () {
      window.dispatchEvent(new CustomEvent("dg:live-update", {
        detail: { resource: "notifications", action: "status_changed" }
      }));
    }).catch(function () {});
  }

  document.addEventListener("DOMContentLoaded", function () {
    // 1. Top Notification Bar: height sync + smooth persistent dismiss per key (works after live refresh)
    function initSiteNotifBar() {
      var notifBar = document.getElementById("siteNotifBar");
      if (!notifBar) {
        document.documentElement.style.setProperty("--notif-bar-height", "0px");
        return;
      }
      var notifKey = notifBar.getAttribute("data-notif-key") || "";
      var storageKey = notifKey ? DISMISS_STORAGE_PREFIX + notifKey : "";
      try {
        if (storageKey && window.sessionStorage.getItem(storageKey) === "1") {
          notifBar.classList.add("is-dismissed");
          syncNotifBarHeight(notifBar);
        } else {
          syncNotifBarHeight(notifBar);
        }
      } catch (err) {
        syncNotifBarHeight(notifBar);
      }

      var closeNotifBtn = document.getElementById("siteNotifClose") || notifBar.querySelector(".site-notif-bar__close");
      if (closeNotifBtn && closeNotifBtn.dataset.bound !== "1") {
        closeNotifBtn.dataset.bound = "1";
        closeNotifBtn.addEventListener("click", function () {
          var seenUrl = notifBar.getAttribute("data-seen-url");
          var notifId = notifBar.getAttribute("data-notif-id");
          markSeenById(seenUrl, notifId);
          notifBar.classList.add("is-dismissed");
          syncNotifBarHeight(notifBar);
          try {
            if (storageKey) window.sessionStorage.setItem(storageKey, "1");
          } catch (err) {}
          setTimeout(function () {
            if (notifBar.parentElement) notifBar.remove();
          }, 260);
        });
      }
    }

    initSiteNotifBar();
    window.addEventListener("resize", function () {
      syncNotifBarHeight(document.getElementById("siteNotifBar"));
    });
    window.addEventListener("dg:site-notif-refreshed", initSiteNotifBar);

    // 2. Django toast messages: single clean dismiss handler + 6s auto-hide
    document.querySelectorAll(".message").forEach(function (el) {
      var closeBtn = el.querySelector(".message-close");
      if (closeBtn) {
        closeBtn.addEventListener("click", function () {
          dismissMessage(el);
        });
      }
      setTimeout(function () {
        dismissMessage(el);
      }, 6000);
    });

    // 3. Popup decision for a member's QR pickup request.
    var pickupModal = document.getElementById("pickupApprovalModal");
    if (pickupModal) {
      var pickupUrl = pickupModal.getAttribute("data-pending-url");
      var dismissUrl = pickupModal.getAttribute("data-dismiss-url");
      var activePickupId = "";
      var activePickupVersion = "";
      var dismissedPickupVersion = "";
      var requestedPickupId = new URLSearchParams(window.location.search).get("pickup_approval");

      function pickupWasDismissed(version) {
        if (!version) return false;
        if (dismissedPickupVersion === version) return true;
        try {
          return window.sessionStorage.getItem("dg-pickup-dismissed-v:" + version) === "1";
        } catch (error) {
          return false;
        }
      }

      function clearPickupDismissal(version) {
        if (dismissedPickupVersion === version) dismissedPickupVersion = "";
        if (!version) return;
        try {
          window.sessionStorage.removeItem("dg-pickup-dismissed-v:" + version);
        } catch (error) {}
      }

      function notifyPickupDismissed(bookingId) {
        if (!dismissUrl || !bookingId) return;
        var csrfField = pickupModal.querySelector('input[name="csrfmiddlewaretoken"]');
        if (!csrfField) return;
        var body = new URLSearchParams();
        body.set("booking_id", bookingId);
        fetch(dismissUrl, {
          method: "POST",
          credentials: "same-origin",
          headers: {
            "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
            "X-CSRFToken": csrfField.value,
            "X-Requested-With": "XMLHttpRequest"
          },
          body: body.toString(),
          keepalive: true
        }).catch(function () {});
      }

      function closePickupPopup(remember) {
        var closingBookingId = activePickupId;
        pickupModal.hidden = true;
        if (!remember || !activePickupVersion) return;
        requestedPickupId = null;
        try {
          var cleanUrl = new URL(window.location.href);
          if (cleanUrl.searchParams.has("pickup_approval")) {
            cleanUrl.searchParams.delete("pickup_approval");
            window.history.replaceState({}, "", cleanUrl.toString());
          }
        } catch (error) {}
        dismissedPickupVersion = activePickupVersion;
        try {
          window.sessionStorage.setItem("dg-pickup-dismissed-v:" + activePickupVersion, "1");
        } catch (error) {}
        notifyPickupDismissed(closingBookingId);
      }

      async function refreshPickupPopup() {
        if (!pickupUrl) return;
        try {
          var fetchUrl = pickupUrl;
          if (requestedPickupId) {
            fetchUrl += (pickupUrl.indexOf("?") === -1 ? "?" : "&") + "booking_id=" + encodeURIComponent(requestedPickupId);
          }
          var response = await fetch(fetchUrl, {
            method: "GET",
            credentials: "same-origin",
            headers: { "X-Requested-With": "XMLHttpRequest" },
            cache: "no-store"
          });
          if (!response.ok) return;

          var data = await response.json();
          if (!data.pending) {
            activePickupId = "";
            activePickupVersion = "";
            dismissedPickupVersion = "";
            pickupModal.hidden = true;
            return;
          }

          var bookingId = String(data.booking_id);
          var version = String(data.version || bookingId);
          document.getElementById("pickupApprovalBookingId").value = bookingId;
          document.getElementById("pickupApprovalTitle").textContent = data.book;
          document.getElementById("pickupApprovalSummary").textContent = "A member scanned the reserved physical copy. Choose whether to issue or reject this pickup.";
          document.getElementById("pickupApprovalMember").textContent = data.member + " · " + data.role;
          document.getElementById("pickupApprovalCopy").textContent = data.copy_id;
          document.getElementById("pickupApprovalReservation").textContent = data.reservation;
          document.getElementById("pickupApprovalExpires").textContent = new Date(data.expires_at).toLocaleTimeString();

          activePickupId = bookingId;
          activePickupVersion = version;
          if (requestedPickupId === bookingId) {
            clearPickupDismissal(version);
            pickupModal.hidden = false;
            return;
          }
          pickupModal.hidden = pickupWasDismissed(version);
        } catch (error) {
          // The pickup desk may be unavailable to non-library staff accounts.
        }
      }

      var closePickupButton = document.getElementById("pickupApprovalClose");
      if (closePickupButton) {
        closePickupButton.addEventListener("click", function () {
          closePickupPopup(true);
        });
      }
      pickupModal.addEventListener("click", function (event) {
        if (event.target === pickupModal) closePickupPopup(true);
      });
      document.addEventListener("keydown", function (event) {
        if (event.key === "Escape" && !pickupModal.hidden) closePickupPopup(true);
      });
      refreshPickupPopup();
      window.setInterval(refreshPickupPopup, 3000);
      window.addEventListener("dg:live-update", function (event) {
        if (event.detail && event.detail.resource === "notifications") refreshPickupPopup();
      });
      window.addEventListener("dg:live-connection", function (event) {
        if (event.detail && event.detail.status === "connected") refreshPickupPopup();
      });
    }

    // 4. Topbar notification bell dropdown (viewport-safe on mobile)
    var bellBtn = document.getElementById("adminNotifBell");
    var dropdown = document.getElementById("adminNotifDropdown");
    var wrapper = document.getElementById("adminNotifWrapper");
    if (bellBtn && dropdown && wrapper) {
      function markVisibleNotificationsSeen() {
        var seenUrl = wrapper.getAttribute("data-seen-url");
        var items = Array.from(dropdown.querySelectorAll('[data-unread="true"][data-notification-id]'));
        var csrfField = dropdown.querySelector('input[name="csrfmiddlewaretoken"]');
        if (!seenUrl || !items.length || !csrfField) return;

        Promise.all(items.map(function (item) {
          var body = new URLSearchParams();
          body.set("notification_id", item.getAttribute("data-notification-id"));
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
            if (!response.ok) return;
            item.removeAttribute("data-unread");
            item.classList.remove("notif-dropdown__item--unread");
            var dot = item.querySelector(".notif-dropdown__dot");
            if (dot) dot.classList.add("notif-dropdown__dot--read");
          }).catch(function () {});
        })).then(function () {
          window.dispatchEvent(new CustomEvent("dg:live-update", {
            detail: { resource: "notifications", action: "status_changed" }
          }));
        });
      }

      window.addEventListener("dg:topbar-refreshed", function () {
        if (dropdown.classList.contains("is-open")) markVisibleNotificationsSeen();
      });

      function positionDropdown() {
        if (window.innerWidth <= 640) {
          var rect = bellBtn.getBoundingClientRect();
          dropdown.style.top = Math.min(rect.bottom + 8, window.innerHeight - 160) + "px";
        } else {
          dropdown.style.top = "";
        }
      }

      bellBtn.addEventListener("click", function (e) {
        e.stopPropagation();
        positionDropdown();
        var isOpen = dropdown.classList.toggle("is-open");
        bellBtn.setAttribute("aria-expanded", isOpen ? "true" : "false");
        if (isOpen) markVisibleNotificationsSeen();
      });

      window.addEventListener("resize", function () {
        if (dropdown.classList.contains("is-open")) {
          positionDropdown();
        }
      });

      document.addEventListener("click", function (e) {
        if (!wrapper.contains(e.target)) {
          dropdown.classList.remove("is-open");
          bellBtn.setAttribute("aria-expanded", "false");
        }
      });

      document.addEventListener("keydown", function (e) {
        if (e.key === "Escape") {
          dropdown.classList.remove("is-open");
          bellBtn.setAttribute("aria-expanded", "false");
        }
      });
    }
  });
})();
