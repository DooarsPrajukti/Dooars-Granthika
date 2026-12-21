const { contextBridge } = require("electron");

contextBridge.exposeInMainWorld("dooarsDesktop", {
  isOfflineDesktop: false,
  platform: process.platform,
});
