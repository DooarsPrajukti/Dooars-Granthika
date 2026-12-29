(function () {
    "use strict";

    if (window.__dgLiveSyncStarted) return;
    window.__dgLiveSyncStarted = true;

    (function guardLogoutHistory() {
        var marker = "dg-signed-out";
        try {
            var currentUrl = new URL(window.location.href);
            if (currentUrl.pathname !== "/") sessionStorage.removeItem(marker);
        } catch (error) {}
        window.addEventListener("pageshow", function (event) {
            if (!event.persisted) return;
            try {
                if (sessionStorage.getItem(marker) === "1") {
                    window.location.replace("/");
                    return;
                }
            } catch (error) {}
            window.location.reload();
        });
    })();

    var socket = null;
    var reconnectTimer = null;
    var reconnectDelay = 1000;
    var stopped = false;
    var hasConnectedOnce = false;
    var needsReconnectSync = false;
    var dispatchedConnectForCurrentSocket = false;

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
        dispatchedConnectForCurrentSocket = false;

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
            if (!dispatchedConnectForCurrentSocket) {
                dispatchedConnectForCurrentSocket = true;
                var reconnected = needsReconnectSync;
                hasConnectedOnce = true;
                needsReconnectSync = false;
                dispatch("dg:live-connection", {
                    status: "connected",
                    reconnected: reconnected
                });
            }
        });

        socket.addEventListener("message", function (event) {
            var data;

            try {
                data = JSON.parse(event.data);
            } catch (error) {
                return;
            }

            if (data.type === "connected") {
                if (!dispatchedConnectForCurrentSocket) {
                    dispatchedConnectForCurrentSocket = true;
                    var reconnected = needsReconnectSync;
                    hasConnectedOnce = true;
                    needsReconnectSync = false;
                    dispatch("dg:live-connection", {
                        status: "connected",
                        reconnected: reconnected
                    });
                }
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
            dispatchedConnectForCurrentSocket = false;
            if (hasConnectedOnce) {
                needsReconnectSync = true;
            }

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
                window.dispatchEvent(new CustomEvent("dg:prebookings-refreshed"));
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
                window.dispatchEvent(new CustomEvent("dg:topbar-refreshed"));
            } catch (error) {
                console.warn("Topbar notification refresh failed.");
            }
        })().finally(function () {
            topbarRefreshPromise = null;
        });

        return topbarRefreshPromise;
    }
    function refreshRegistrationsLive() {
        var container = document.getElementById("dg-registrations-live");
        if (!container) return Promise.resolve();
        var refreshUrl = container.getAttribute("data-refresh-url") || window.location.href;
        return (async function () {
            try {
                var response = await fetch(refreshUrl, {
                    method: "GET",
                    credentials: "same-origin",
                    headers: { "X-Requested-With": "XMLHttpRequest" },
                    cache: "no-store"
                });
                if (!response.ok || response.redirected) return;
                var html = await response.text();
                var parsed = new DOMParser().parseFromString(html, "text/html");
                var fresh = parsed.getElementById("dg-registrations-live");
                var current = document.getElementById("dg-registrations-live");
                if (fresh && current) {
                    current.innerHTML = fresh.innerHTML;
                }
            } catch (_err) {}
        })();
    }

    function refreshNotificationsPageLive() {
        var container = document.getElementById("dg-notifications-page-live");
        if (!container) return Promise.resolve();
        var refreshUrl = container.getAttribute("data-refresh-url") || window.location.href;
        return (async function () {
            try {
                var response = await fetch(refreshUrl, {
                    method: "GET",
                    credentials: "same-origin",
                    headers: { "X-DG-Live-Sync": "1" },
                    cache: "no-store"
                });
                if (!response.ok || response.redirected) return;
                var html = await response.text();
                var parsed = new DOMParser().parseFromString(html, "text/html");
                var fresh = parsed.getElementById("dg-notifications-page-live");
                var current = document.getElementById("dg-notifications-page-live");
                if (fresh && current) {
                    current.innerHTML = fresh.innerHTML;
                }
            } catch (_err) {}
        })();
    }

    function refreshAdminLiveSections() {
        refreshAdminFragment("dg-admin-prebookings-live");
        refreshAdminFragment("dg-admin-notification-badge");
        refreshAdminFragment("dg-admin-registration-badge");
        refreshAdminFragment("dg-site-notif-live").then(function () {
            window.dispatchEvent(new CustomEvent("dg:site-notif-refreshed"));
        });
        refreshTopbarNotifications();
        refreshNotificationsPageLive();
    }

    window.addEventListener("dg:live-update", function (event) {
        if (
            event.detail &&
            (
                event.detail.resource === "prebookings" ||
                event.detail.resource === "notifications" ||
                event.detail.resource === "registrations" ||
                event.detail.resource === "acquisitions" ||
                event.detail.resource === "transactions" ||
                event.detail.resource === "finance"
            )
        ) {
            refreshAdminLiveSections();
            if (event.detail.resource === "registrations") {
                refreshRegistrationsLive();
            }
        }
    });

    window.addEventListener("dg:live-connection", function (event) {
        if (event.detail && event.detail.status === "connected") {
            refreshAdminLiveSections();
        }
    });
    // --------------------------------------------------
    // PORTAL NOTIFICATION STRIP + UNREAD COUNT REFRESH
    // --------------------------------------------------

    var portalNotificationRefreshPromise = null;
    var portalNotificationRefreshPending = false;

    function refreshPortalNotifications() {
        var countWrapper = document.getElementById("dg-portal-notification-count");
        var stripWrapper = document.getElementById("dg-portal-notifications-live");

        if (!countWrapper || !stripWrapper) return Promise.resolve();

        if (portalNotificationRefreshPromise) {
            portalNotificationRefreshPending = true;
            return portalNotificationRefreshPromise;
        }

        var refreshUrl = countWrapper.getAttribute("data-refresh-url");
        if (!refreshUrl) return Promise.resolve();

        portalNotificationRefreshPromise = (async function () {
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

                var newCount = parsed.getElementById("dg-portal-notification-count-content");
                var newStrip = parsed.getElementById("dg-portal-notifications-content");

                var currentCount = document.getElementById("dg-portal-notification-count");
                var currentStrip = document.getElementById("dg-portal-notifications-live");

                if (newCount && currentCount) {
                    currentCount.innerHTML = newCount.innerHTML;
                }

                if (newStrip && currentStrip) {
                    currentStrip.innerHTML = newStrip.innerHTML;
                }
            } catch (error) {
                console.warn("Portal notification refresh failed.");
            }
        })().finally(function () {
            portalNotificationRefreshPromise = null;

            if (portalNotificationRefreshPending) {
                portalNotificationRefreshPending = false;
                refreshPortalNotifications();
            }
        });

        return portalNotificationRefreshPromise;
    }

    // --------------------------------------------------
    // PORTAL LOANS LIVE REFRESH
    // --------------------------------------------------

    var portalLoansRefreshPromise = null;
    var portalLoansRefreshPending = false;

    function refreshPortalLoans() {
        var container = document.getElementById("dg-portal-loans-live");

        if (!container) return Promise.resolve();

        if (portalLoansRefreshPromise) {
            portalLoansRefreshPending = true;
            return portalLoansRefreshPromise;
        }

        var refreshUrl = container.getAttribute("data-refresh-url");
        if (!refreshUrl) return Promise.resolve();

        portalLoansRefreshPromise = (async function () {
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

                var fresh = parsed.getElementById("dg-portal-loans-live");
                var current = document.getElementById("dg-portal-loans-live");

                if (fresh && current) {
                    current.innerHTML = fresh.innerHTML;
                }
            } catch (error) {
                console.warn("Portal loans live refresh failed.");
            }
        })().finally(function () {
            portalLoansRefreshPromise = null;

            if (portalLoansRefreshPending) {
                portalLoansRefreshPending = false;
                refreshPortalLoans();
            }
        });

        return portalLoansRefreshPromise;
    }

    // --------------------------------------------------
    // ADMIN TRANSACTION LIST LIVE REFRESH
    // --------------------------------------------------

    var transactionListRefreshPromise = null;
    var transactionListRefreshPending = false;

    function refreshTransactionList() {
        var container = document.getElementById("dg-admin-transactions-live");

        if (!container) return Promise.resolve();

        if (transactionListRefreshPromise) {
            transactionListRefreshPending = true;
            return transactionListRefreshPromise;
        }

        var refreshUrl = container.getAttribute("data-refresh-url");
        if (!refreshUrl) return Promise.resolve();

        var url = new URL(refreshUrl, window.location.href);
        url.search = window.location.search;

        transactionListRefreshPromise = (async function () {
            try {
                var response = await fetch(url.toString(), {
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

                var fresh = parsed.getElementById("dg-admin-transactions-live");
                var current = document.getElementById("dg-admin-transactions-live");

                if (fresh && current) {
                    current.replaceWith(fresh);

                    window.dispatchEvent(
                        new CustomEvent("dg:transaction-fragment-replaced")
                    );
                }
            } catch (error) {
                console.warn("Admin transaction live refresh failed.");
            }
        })().finally(function () {
            transactionListRefreshPromise = null;

            if (transactionListRefreshPending) {
                transactionListRefreshPending = false;
                refreshTransactionList();
            }
        });

        return transactionListRefreshPromise;
    }

    // Transaction events refresh Admin Transactions and the relevant Member Loans page.
    window.addEventListener("dg:live-update", function (event) {
        if (!event.detail) return;

        if (event.detail.resource === "transactions") {
            refreshTransactionList();
            refreshPortalLoans();
        }

        if (
            event.detail.resource === "notifications" ||
            event.detail.resource === "acquisitions" ||
            event.detail.resource === "prebookings" ||
            event.detail.resource === "finance"
        ) {
            refreshPortalNotifications();
        }
    });

    // Restore current data ONLY after an actual reconnect (not initial page load).
    window.addEventListener("dg:live-connection", function (event) {
        if (event.detail && event.detail.status === "connected" && event.detail.reconnected) {
            refreshPortalNotifications();
            refreshPortalLoans();
            refreshTransactionList();
        }
    });

    // --------------------------------------------------
    // UNIVERSAL SMART REAL-TIME PAGE SYNC (Admin & Portal)
    // Keeps every page synchronized without manual refresh
    // while preserving active form inputs, modals & charts.
    // --------------------------------------------------

    var universalSyncTimer = null;
    var universalSyncRunning = false;
    var universalSyncQueued = false;
    var deferredPageSync = false;
    var isSubmittingForm = false;
    var dirtyPostForms = new WeakSet();
    var hiddenAt = 0;

    function getLivePageRoot() {
        return (
            document.getElementById("dg-portal-page-root") ||
            document.getElementById("dg-live-page-root")
        );
    }

    document.addEventListener("input", function (event) {
        var form = event.target && event.target.form;
        if (form && String(form.method || "").toLowerCase() === "post") {
            dirtyPostForms.add(form);
        }
    }, true);

    document.addEventListener("change", function (event) {
        var form = event.target && event.target.form;
        if (form && String(form.method || "").toLowerCase() === "post") {
            dirtyPostForms.add(form);
        }
    }, true);

    document.addEventListener("submit", function () {
        isSubmittingForm = true;
    }, true);

    function hasDirtyPostForm(scope) {
        if (!scope) return false;
        var forms = scope.querySelectorAll('form[method="post"], form[method="POST"]');
        for (var i = 0; i < forms.length; i++) {
            if (dirtyPostForms.has(forms[i])) return true;
        }
        return false;
    }

    function hasOpenModal() {
        var candidates = document.querySelectorAll(
            '[role="dialog"], .modal, .pickup-approval-modal, [data-modal]'
        );
        for (var i = 0; i < candidates.length; i++) {
            var el = candidates[i];
            if (el.hidden || el.classList.contains("is-hidden")) continue;
            var style = window.getComputedStyle(el);
            if (style.display !== "none" && style.visibility !== "hidden" && el.offsetParent !== null) {
                return true;
            }
        }
        return false;
    }

    function isInputFocusedInside(scope) {
        var active = document.activeElement;
        if (!active || !scope || !scope.contains(active)) return false;
        var tag = (active.tagName || "").toUpperCase();
        return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || active.isContentEditable;
    }

    function isSafeRegionElement(el) {
        if (!el) return false;
        if (el.querySelector("canvas, script")) return false;
        if (isInputFocusedInside(el)) return false;
        if (hasDirtyPostForm(el)) return false;
        return true;
    }

    function patchSafeRegions(freshDoc, currentRoot) {
        var patchedAny = false;
        var selectors = [
            "[data-live-sync]",
            "#dg-notifications-page-live",
            "#dg-registrations-live",
            "#dg-admin-transactions-live",
            "#dg-portal-loans-live",
            "#dg-prebookings-live",
            "#dg-admin-prebookings-live",
            ".kpi-grid",
            ".metrics-grid",
            ".stats-grid",
            ".notif-strip",
            ".table-wrap",
            ".table-responsive",
            ".books-table-wrap",
            ".members-table-wrapper",
            ".fin-table-wrap",
            ".al-table-responsive",
            ".overdue-table-wrapper",
            ".pb-table-wrap",
            ".data-table-wrap"
        ];

        for (var s = 0; s < selectors.length; s++) {
            var sel = selectors[s];
            var curList = currentRoot.querySelectorAll(sel);
            var freshList = freshDoc.querySelectorAll(sel);
            if (!curList.length || curList.length !== freshList.length) continue;

            for (var i = 0; i < curList.length; i++) {
                var curEl = curList[i];
                var freshEl = freshList[i];
                if (!curEl || !freshEl) continue;
                if (!isSafeRegionElement(curEl) || freshEl.querySelector("canvas, script")) continue;
                if (curEl.innerHTML !== freshEl.innerHTML) {
                    curEl.innerHTML = freshEl.innerHTML;
                    patchedAny = true;
                }
            }
        }
        return patchedAny;
    }

    async function runUniversalSync() {
        var currentRoot = getLivePageRoot();
        if (!currentRoot || isSubmittingForm) return;

        if (hasOpenModal()) {
            deferredPageSync = true;
            return;
        }

        if (universalSyncRunning) {
            universalSyncQueued = true;
            return;
        }

        universalSyncRunning = true;
        try {
            var response = await fetch(window.location.href, {
                method: "GET",
                credentials: "same-origin",
                headers: {
                    "X-DG-Live-Sync": "1"
                },
                cache: "no-store"
            });

            if (!response.ok || response.redirected) return;
            var ctype = (response.headers.get("Content-Type") || "").toLowerCase();
            if (ctype.indexOf("text/html") === -1) return;

            var html = await response.text();
            var parsed = new DOMParser().parseFromString(html, "text/html");
            var freshRoot = parsed.getElementById(currentRoot.id);
            if (!freshRoot) return;

            var liveRoot = getLivePageRoot();
            if (!liveRoot || liveRoot.id !== currentRoot.id) return;

            var editing = isInputFocusedInside(liveRoot) || hasDirtyPostForm(liveRoot) || hasOpenModal();
            var hasComplexNodes = Boolean(
                liveRoot.querySelector("canvas, script") || freshRoot.querySelector("canvas, script")
            );

            if (!editing && !hasComplexNodes) {
                if (liveRoot.innerHTML !== freshRoot.innerHTML) {
                    var prevX = window.scrollX;
                    var prevY = window.scrollY;
                    liveRoot.innerHTML = freshRoot.innerHTML;
                    window.scrollTo(prevX, prevY);
                    dispatch("dg:live-page-updated", { rootId: liveRoot.id });
                }
                deferredPageSync = false;
            } else {
                var patched = patchSafeRegions(parsed, liveRoot);
                if (patched) {
                    dispatch("dg:live-page-updated", { rootId: liveRoot.id, partial: true });
                }
                if (editing) {
                    deferredPageSync = true;
                }
            }
        } catch (_err) {
            // Silent ignore on transient network interruption
        } finally {
            universalSyncRunning = false;
            if (universalSyncQueued) {
                universalSyncQueued = false;
                scheduleUniversalSync("queued");
            }
        }
    }

    function scheduleUniversalSync() {
        if (stopped || isSubmittingForm || !getLivePageRoot()) return;
        if (universalSyncTimer !== null) {
            window.clearTimeout(universalSyncTimer);
        }
        universalSyncTimer = window.setTimeout(function () {
            universalSyncTimer = null;
            runUniversalSync();
        }, 140);
    }

    window.addEventListener("dg:live-update", function (event) {
        if (!event.detail || !event.detail.resource) return;
        scheduleUniversalSync(event.detail.resource);
    });

    window.addEventListener("dg:live-connection", function (event) {
        if (event.detail && event.detail.status === "connected" && event.detail.reconnected) {
            scheduleUniversalSync("reconnect");
        }
    });

    document.addEventListener("focusout", function () {
        if (deferredPageSync) {
            deferredPageSync = false;
            scheduleUniversalSync("blur");
        }
    });

    document.addEventListener("visibilitychange", function () {
        if (document.visibilityState === "hidden") {
            hiddenAt = Date.now();
            return;
        }
        if (document.visibilityState === "visible" && hiddenAt && (Date.now() - hiddenAt) >= 2000) {
            hiddenAt = 0;
            refreshAdminLiveSections();
            refreshPortalNotifications();
            scheduleUniversalSync("visibility");
        }
    });

})();
