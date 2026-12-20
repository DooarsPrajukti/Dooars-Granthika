/* Notification banner & message toast helpers */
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
  });
})();
