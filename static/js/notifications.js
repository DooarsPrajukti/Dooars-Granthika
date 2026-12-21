/* Notification banner, bell dropdown & message toast helpers */
(function () {
  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll(".message").forEach(function (el) {
      setTimeout(function () {
        if (el.parentElement) {
          el.style.transition = "opacity 0.3s";
          el.style.opacity = "0";
          setTimeout(function () { el.remove(); }, 350);
        }
      }, 6000);
    });

    var bellBtn = document.getElementById("adminNotifBell");
    var dropdown = document.getElementById("adminNotifDropdown");
    var wrapper = document.getElementById("adminNotifWrapper");
    if (bellBtn && dropdown && wrapper) {
      bellBtn.addEventListener("click", function (e) {
        e.stopPropagation();
        var isOpen = dropdown.classList.toggle("is-open");
        bellBtn.setAttribute("aria-expanded", isOpen ? "true" : "false");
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
