const { app, BrowserWindow, Menu, dialog, shell } = require("electron");
const { spawn, execSync } = require("child_process");
const fs = require("fs");
const http = require("http");
const net = require("net");
const path = require("path");

let mainWindow = null;
let splashWindow = null;
let djangoProcess = null;
let serverPort = null;

const PROJECT_ROOT = path.resolve(__dirname, "..");
const DATA_DIR = path.join(app.getPath("userData"), "data");
const DB_PATH = path.join(DATA_DIR, "dooars_granthika.sqlite3");
const LOG_PATH = path.join(DATA_DIR, "server.log");

function ensureDataDir() {
  if (!fs.existsSync(DATA_DIR)) {
    fs.mkdirSync(DATA_DIR, { recursive: true });
  }
}

function getFreePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.unref();
    srv.on("error", reject);
    srv.listen(0, "127.0.0.1", () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
  });
}

function findPythonExecutable() {
  const candidates = [
    path.join(PROJECT_ROOT, ".venv", "Scripts", "python.exe"),
    path.join(PROJECT_ROOT, "..", ".venv", "Scripts", "python.exe"),
    path.join(PROJECT_ROOT, "python", "python.exe"),
    process.env.DG_PYTHON_PATH,
    "python",
    "python3",
  ].filter(Boolean);

  for (const candidate of candidates) {
    if (candidate === "python" || candidate === "python3") {
      return candidate;
    }
    if (fs.existsSync(candidate)) {
      try {
        execSync(`"${candidate}" --version`, { stdio: "ignore" });
        return candidate;
      } catch (_) {
        // Broken venv shim; continue searching
      }
    }
  }
  return "python";
}

function createSplashWindow() {
  splashWindow = new BrowserWindow({
    width: 460,
    height: 300,
    frame: false,
    transparent: false,
    resizable: false,
    alwaysOnTop: true,
    icon: path.join(PROJECT_ROOT, "static", "assets", "img", "logo2.png"),
    webPreferences: {
      contextIsolation: true,
    },
  });
  splashWindow.loadFile(path.join(__dirname, "splash.html"));
}

function createMainWindow(url) {
  mainWindow = new BrowserWindow({
    width: 1360,
    height: 860,
    minWidth: 1024,
    minHeight: 700,
    title: "Dooars Granthika — Offline Edition",
    icon: path.join(PROJECT_ROOT, "static", "assets", "img", "logo2.png"),
    show: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });

  mainWindow.loadURL(url);
  mainWindow.once("ready-to-show", () => {
    if (splashWindow && !splashWindow.isDestroyed()) {
      splashWindow.close();
      splashWindow = null;
    }
    mainWindow.maximize();
    mainWindow.show();
  });

  mainWindow.on("closed", () => {
    mainWindow = null;
  });

  buildAppMenu();
}

function buildAppMenu() {
  const template = [
    {
      label: "File",
      submenu: [
        {
          label: "Backup SQLite Database...",
          click: async () => {
            if (!fs.existsSync(DB_PATH)) {
              dialog.showErrorBox("Backup", "Database file has not been created yet.");
              return;
            }
            const stamp = new Date().toISOString().slice(0, 10);
            const res = await dialog.showSaveDialog(mainWindow, {
              title: "Save Database Backup",
              defaultPath: `dooars_granthika_backup_${stamp}.sqlite3`,
              filters: [{ name: "SQLite Database", extensions: ["sqlite3", "db"] }],
            });
            if (!res.canceled && res.filePath) {
              fs.copyFileSync(DB_PATH, res.filePath);
              dialog.showMessageBox(mainWindow, {
                type: "info",
                title: "Backup Complete",
                message: `Database backed up successfully to:\n${res.filePath}`,
              });
            }
          },
        },
        {
          label: "Open Data Folder",
          click: () => shell.openPath(DATA_DIR),
        },
        { type: "separator" },
        { role: "quit", label: "Exit Dooars Granthika" },
      ],
    },
    {
      label: "View",
      submenu: [
        { role: "reload" },
        { role: "forceReload" },
        { type: "separator" },
        { role: "resetZoom" },
        { role: "zoomIn" },
        { role: "zoomOut" },
        { type: "separator" },
        { role: "togglefullscreen" },
      ],
    },
    {
      label: "Navigation",
      submenu: [
        {
          label: "Home / Dashboard",
          click: () => mainWindow && mainWindow.loadURL(`http://127.0.0.1:${serverPort}/authentication/admin_dashboard/`),
        },
        {
          label: "Back",
          click: () => mainWindow && mainWindow.webContents.goBack(),
        },
        {
          label: "Forward",
          click: () => mainWindow && mainWindow.webContents.goForward(),
        },
        {
          label: "Print Current Page",
          accelerator: "CmdOrCtrl+P",
          click: () => mainWindow && mainWindow.webContents.print(),
        },
      ],
    },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

function waitForServer(port, timeoutMs = 45000) {
  const start = Date.now();
  return new Promise((resolve, reject) => {
    function ping() {
      const req = http.get(`http://127.0.0.1:${port}/authentication/sign_in/`, (res) => {
        res.resume();
        resolve();
      });
      req.on("error", () => {
        if (Date.now() - start > timeoutMs) {
          reject(new Error("Timed out waiting for local Django server."));
        } else {
          setTimeout(ping, 400);
        }
      });
      req.setTimeout(1500, () => req.destroy());
    }
    ping();
  });
}

function startDjangoServer(port) {
  ensureDataDir();
  const pythonExe = findPythonExecutable();
  const launcherPath = path.join(__dirname, "launcher.py");
  const parentVenvSitePackages = path.join(PROJECT_ROOT, "..", ".venv", "Lib", "site-packages");
  const localVenvSitePackages = path.join(PROJECT_ROOT, ".venv", "Lib", "site-packages");

  const extraPyPath = [PROJECT_ROOT, localVenvSitePackages, parentVenvSitePackages]
    .filter((p) => fs.existsSync(p))
    .join(path.delimiter);

  const env = {
    ...process.env,
    PYTHONUNBUFFERED: "1",
    PYTHONPATH: process.env.PYTHONPATH
      ? `${extraPyPath}${path.delimiter}${process.env.PYTHONPATH}`
      : extraPyPath,
    DB_ENGINE: "sqlite3",
    SQLITE_PATH: DB_PATH,
    DG_OFFLINE_MODE: "True",
    DG_PORT: String(port),
    DEBUG: "False",
    ALLOWED_HOSTS: "127.0.0.1,localhost",
    SECURE_SSL_REDIRECT: "False",
    SESSION_COOKIE_SECURE: "False",
    CSRF_COOKIE_SECURE: "False",
  };

  const logStream = fs.createWriteStream(LOG_PATH, { flags: "a" });
  djangoProcess = spawn(pythonExe, [launcherPath], {
    cwd: PROJECT_ROOT,
    env,
    windowsHide: true,
  });

  djangoProcess.stdout.pipe(logStream);
  djangoProcess.stderr.pipe(logStream);

  djangoProcess.on("exit", (code) => {
    if (code !== 0 && code !== null && mainWindow === null) {
      dialog.showErrorBox(
        "Server Error",
        `Dooars Granthika offline backend exited with code ${code}.\nCheck log: ${LOG_PATH}`
      );
      app.quit();
    }
  });
}

function stopDjangoServer() {
  if (!djangoProcess) return;
  try {
    if (process.platform === "win32") {
      execSync(`taskkill /pid ${djangoProcess.pid} /T /F`, { stdio: "ignore" });
    } else {
      djangoProcess.kill("SIGTERM");
    }
  } catch (_) {
    // Process already exited
  }
  djangoProcess = null;
}

app.whenReady().then(async () => {
  try {
    createSplashWindow();
    serverPort = await getFreePort();
    startDjangoServer(serverPort);
    await waitForServer(serverPort);
    createMainWindow(`http://127.0.0.1:${serverPort}/authentication/sign_in/`);
  } catch (err) {
    if (splashWindow && !splashWindow.isDestroyed()) splashWindow.close();
    dialog.showErrorBox(
      "Startup Failed",
      `Could not start Dooars Granthika Offline.\n\n${err.message}\n\nLog: ${LOG_PATH}`
    );
    stopDjangoServer();
    app.quit();
  }
});

app.on("before-quit", () => {
  stopDjangoServer();
});

app.on("window-all-closed", () => {
  stopDjangoServer();
  if (process.platform !== "darwin") app.quit();
});
