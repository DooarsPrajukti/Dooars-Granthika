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

  document.addEventListener("DOMContentLoaded", function () {
    // 1. Top Notification Bar: height sync + smooth persistent dismiss per key
    var notifBar = document.getElementById("siteNotifBar");
    if (notifBar) {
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

      window.addEventListener("resize", function () {
        syncNotifBarHeight(notifBar);
      });

      var closeNotifBtn = document.getElementById("siteNotifClose") || notifBar.querySelector(".site-notif-bar__close");
      if (closeNotifBtn) {
        closeNotifBtn.addEventListener("click", function () {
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
    } else {
      document.documentElement.style.setProperty("--notif-bar-height", "0px");
    }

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

    // 3. Topbar notification bell dropdown (viewport-safe on mobile)
    var bellBtn = document.getElementById("adminNotifBell");
    var dropdown = document.getElementById("adminNotifDropdown");
    var wrapper = document.getElementById("adminNotifWrapper");
    if (bellBtn && dropdown && wrapper) {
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
