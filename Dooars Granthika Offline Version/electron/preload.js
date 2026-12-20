const { contextBridge } = require("electron");

contextBridge.exposeInMainWorld("dooarsDesktop", {
  isOfflineDesktop: true,
  platform: process.platform,
});
