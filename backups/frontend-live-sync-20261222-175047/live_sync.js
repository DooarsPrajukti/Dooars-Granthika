(function () {
    "use strict";

    if (window.__dgLiveSyncStarted) return;
    window.__dgLiveSyncStarted = true;

    var socket = null;
    var reconnectTimer = null;
    var reconnectDelay = 1000;
    var stopped = false;

    function dispatch(name, detail) {
        window.dispatchEvent(
            new CustomEvent(name, { detail: detail || {} })
        );
    }

    function scheduleReconnect() {
        if (stopped || reconnectTimer !== null) return;

        var delay = reconnectDelay;
        reconnectDelay = Math.min(reconnectDelay * 2, 30000);

        reconnectTimer = window.setTimeout(function () {
            reconnectTimer = null;
            connect();
        }, delay);
    }

    function connect() {
        if (stopped) return;

        if (
            socket &&
            (socket.readyState === WebSocket.CONNECTING ||
             socket.readyState === WebSocket.OPEN)
        ) {
            return;
        }

        var url = new URL("/ws/live/", window.location.href);
        url.protocol = window.location.protocol === "https:" ? "wss:" : "ws:";

        try {
            socket = new WebSocket(url.toString());
        } catch (error) {
            dispatch("dg:live-connection", {
                status: "error"
            });
            scheduleReconnect();
            return;
        }

        socket.addEventListener("open", function () {
            reconnectDelay = 1000;

            dispatch("dg:live-connection", {
                status: "connected"
            });
        });

        socket.addEventListener("message", function (event) {
            var data;

            try {
                data = JSON.parse(event.data);
            } catch (error) {
                return;
            }

            if (data.type === "connected") {
                dispatch("dg:live-connection", {
                    status: "connected"
                });
                return;
            }

            if (
                data.type === "update" &&
                typeof data.resource === "string"
            ) {
                dispatch("dg:live-update", {
                    resource: data.resource,
                    action: data.action || "changed"
                });
            }
        });

        socket.addEventListener("close", function (event) {
            socket = null;

            dispatch("dg:live-connection", {
                status: "disconnected",
                code: event.code
            });

            if ([1008, 4401, 4403].indexOf(event.code) !== -1) {
                stopped = true;
                return;
            }

            scheduleReconnect();
        });

        socket.addEventListener("error", function () {
            dispatch("dg:live-connection", {
                status: "error"
            });

            if (socket && socket.readyState < WebSocket.CLOSING) {
                socket.close();
            }
        });
    }

    window.addEventListener("pagehide", function () {
        stopped = true;

        if (reconnectTimer !== null) {
            window.clearTimeout(reconnectTimer);
            reconnectTimer = null;
        }

        if (socket) {
            socket.close(1000, "Page leaving");
            socket = null;
        }
    });

    window.addEventListener("pageshow", function (event) {
        if (event.persisted) {
            stopped = false;
            connect();
        }
    });

    connect();

    // Page-specific scripts can listen for:
    // window.addEventListener("dg:live-update", function(event) {...});

    // Refresh the pre-booking list when a live event arrives.
    var prebookingRefreshRunning = false;

    async function refreshPrebookings() {
        var container = document.getElementById("dg-prebookings-live");

        if (!container || prebookingRefreshRunning) return;

        var refreshUrl = container.getAttribute("data-refresh-url");
        if (!refreshUrl) return;

        prebookingRefreshRunning = true;

        try {
            var response = await fetch(refreshUrl, {
                method: "GET",
                credentials: "same-origin",
                headers: {
                    "X-Requested-With": "XMLHttpRequest"
                },
                cache: "no-store"
            });

            if (!response.ok || response.redirected) return;

            var html = await response.text();
            var currentContainer = document.getElementById("dg-prebookings-live");

            if (currentContainer) {
                currentContainer.innerHTML = html;
            }
        } catch (error) {
            console.warn("Pre-booking live refresh failed.");
        } finally {
            prebookingRefreshRunning = false;
        }
    }

    window.addEventListener("dg:live-update", function (event) {
        if (
            event.detail &&
            event.detail.resource === "prebookings"
        ) {
            refreshPrebookings();
        }
    });

    window.addEventListener("dg:live-connection", function (event) {
        if (event.detail && event.detail.status === "connected") {
            refreshPrebookings();
        }
    });

    // Admin dashboard live fragments.
    var adminRefreshPromises = {};

    function refreshAdminFragment(elementId) {
        var container = document.getElementById(elementId);

        if (!container) return Promise.resolve();

        if (adminRefreshPromises[elementId]) {
            return adminRefreshPromises[elementId];
        }

        var refreshUrl = container.getAttribute("data-refresh-url");
        if (!refreshUrl) return Promise.resolve();

        adminRefreshPromises[elementId] = (async function () {
            try {
                var response = await fetch(refreshUrl, {
                    method: "GET",
                    credentials: "same-origin",
                    headers: {
                        "X-Requested-With": "XMLHttpRequest"
                    },
                    cache: "no-store"
                });

                if (!response.ok || response.redirected) return;

                var html = await response.text();
                var current = document.getElementById(elementId);

                if (current) {
                    current.innerHTML = html;
                }
            } catch (error) {
                console.warn("Admin live refresh failed:", elementId);
            }
        })().finally(function () {
            delete adminRefreshPromises[elementId];
        });

        return adminRefreshPromises[elementId];
    }


    // Refresh the top-right notification badge and dropdown.
    var topbarRefreshPromise = null;

    function refreshTopbarNotifications() {
        var wrapper = document.getElementById("adminNotifWrapper");

        if (!wrapper) return Promise.resolve();

        if (topbarRefreshPromise) return topbarRefreshPromise;

        var refreshUrl = wrapper.getAttribute("data-refresh-url");
        if (!refreshUrl) return Promise.resolve();

        topbarRefreshPromise = (async function () {
            try {
                var response = await fetch(refreshUrl, {
                    method: "GET",
                    credentials: "same-origin",
                    headers: {
                        "X-Requested-With": "XMLHttpRequest"
                    },
                    cache: "no-store"
                });

                if (!response.ok || response.redirected) return;

                var html = await response.text();
                var parsed = new DOMParser().parseFromString(html, "text/html");

                var newBadge = parsed.getElementById("dg-topbar-bell-badge");
                var newContent = parsed.getElementById("dg-topbar-dropdown-content");

                var currentBadge = document.getElementById("dg-topbar-bell-badge");
                var currentContent = document.getElementById("dg-topbar-dropdown-content");

                if (newBadge && currentBadge) {
                    currentBadge.innerHTML = newBadge.innerHTML;
                }

                if (newContent && currentContent) {
                    currentContent.innerHTML = newContent.innerHTML;
                }
            } catch (error) {
                console.warn("Topbar notification refresh failed.");
            }
        })().finally(function () {
            topbarRefreshPromise = null;
        });

        return topbarRefreshPromise;
    }
    function refreshAdminLiveSections() {
        refreshAdminFragment("dg-admin-prebookings-live");
        refreshAdminFragment("dg-admin-notification-badge");
        refreshTopbarNotifications();
    }

    window.addEventListener("dg:live-update", function (event) {
        if (
            event.detail &&
            (
                event.detail.resource === "prebookings" ||
                event.detail.resource === "notifications"
            )
        ) {
            refreshAdminLiveSections();
        }
    });

    window.addEventListener("dg:live-connection", function (event) {
        if (event.detail && event.detail.status === "connected") {
            refreshAdminLiveSections();
        }
    });
})();