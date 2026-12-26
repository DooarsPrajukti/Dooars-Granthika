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
})();
