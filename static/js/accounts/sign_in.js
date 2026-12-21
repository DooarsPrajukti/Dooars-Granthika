/**
 * Sign In Authentication
 */

// ===========================
// Message Display
// ===========================
function showMessage(message, type = "success") {
  const msgBox = document.getElementById("status-msg");
  if (msgBox) {
    msgBox.textContent = message;
    msgBox.className = `status ${type}`;
    setTimeout(() => {
      msgBox.textContent = "";
      msgBox.className = "status";
    }, type === "success" ? 8000 : 5000);
  }
}

// ===========================
// Login
// ===========================
async function login() {
  const usernameInput = document.getElementById("username");
  const loginBtn = document.getElementById("loginBtn");
  const btnText = loginBtn?.querySelector(".btn-text");
  const spinner = loginBtn?.querySelector(".loading-spinner");

  const username = usernameInput ? usernameInput.value.trim() : "";

  if (!username) {
    showMessage("⚠️ Please enter your Email ID or Institutional ID!", "warning");
    return;
  }

  if (btnText) btnText.textContent = "Sending OTP...";
  if (spinner) spinner.style.display = "inline-block";
  if (loginBtn) loginBtn.disabled = true;

  document.getElementById("loginForm")?.submit();
}

// ===========================
// Go Back (PyWebView)
// ===========================
function goBack() {
  if (window.pywebview?.api?.go_back) {
    window.pywebview.api.go_back();
  } else {
    window.history.back();
  }
}

// ===========================
// Init
// ===========================
document.addEventListener("DOMContentLoaded", function () {
  console.log("sign_in.js loaded");

  const loginBtn = document.getElementById("loginBtn");

  // PyWebView: intercept click; Django: let form submit naturally
  if (loginBtn && window.pywebview) {
    loginBtn.addEventListener("click", function (e) {
      e.preventDefault();
      login();
    });
  }
});