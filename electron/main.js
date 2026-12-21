const { app, BrowserWindow, Menu, dialog, shell } = require("electron");
const { spawn, execSync } = require("child_process");
const fs = require("fs");
const http = require("http");
const https = require("https");
const net = require("net");
const os = require("os");
const path = require("path");

let mainWindow = null;
let splashWindow = null;
let djangoProcess = null;
let serverPort = null;

const PROJECT_ROOT = path.resolve(__dirname, "..");
const LOG_DIR = path.join(app.getPath("userData"), "logs");
const LOG_PATH = path.join(LOG_DIR, "server.log");

function ensureLogDir() {
  if (!fs.existsSync(LOG_DIR)) {
    fs.mkdirSync(LOG_DIR, { recursive: true });
  }
}

function readEnvFile(envPath) {
  const result = {};
  if (!fs.existsSync(envPath)) return result;
  const lines = fs.readFileSync(envPath, "utf-8").split(/\r?\n/);
  for (const line of lines) {
    const trimmed = line.trim();
    if (!trimmed || trimmed.startsWith("#")) continue;
    const eq = trimmed.indexOf("=");
    if (eq > 0) {
      const k = trimmed.slice(0, eq).trim();
      const v = trimmed.slice(eq + 1).trim().replace(/^["']|["']$/g, "");
      result[k] = v;
    }
  }
  return result;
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
  const home = os.homedir();
  const candidates = [
    path.join(PROJECT_ROOT, ".venv", "Scripts", "python.exe"),
    path.join(PROJECT_ROOT, "python", "python.exe"),
    path.join(home, "AppData", "Roaming", "uv", "python", "cpython-3.14.2-windows-x86_64-none", "python.exe"),
    path.join(home, ".local", "bin", "python3.14.exe"),
    process.env.DG_PYTHON_PATH,
    "python",
    "python3",
  ].filter(Boolean);

  for (const candidate of candidates) {
    if (candidate === "python" || candidate === "python3") {
      try {
        execSync(`${candidate} --version`, { stdio: "ignore" });
        return candidate;
      } catch (_) {
        continue;
      }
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
    icon: path.join(__dirname, "icon.ico"),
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
    title: "Dooars Granthika",
    icon: path.join(__dirname, "icon.ico"),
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

  buildAppMenu(url);
}

function buildAppMenu(baseUrl) {
  const origin = new URL(baseUrl).origin;
  const template = [
    {
      label: "File",
      submenu: [
        {
          label: "Open Logs Folder",
          click: () => shell.openPath(LOG_DIR),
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
          label: "Dashboard",
          click: () => mainWindow && mainWindow.loadURL(`${origin}/authentication/admin_dashboard/`),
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
          label: "Print",
          accelerator: "CmdOrCtrl+P",
          click: () => mainWindow && mainWindow.webContents.print(),
        },
      ],
    },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

function waitForServer(url, timeoutMs = 45000) {
  const start = Date.now();
  const client = url.startsWith("https") ? https : http;
  return new Promise((resolve, reject) => {
    function ping() {
      const req = client.get(url, (res) => {
        res.resume();
        resolve();
      });
      req.on("error", () => {
        if (Date.now() - start > timeoutMs) {
          reject(new Error("Timed out waiting for Dooars Granthika server."));
        } else {
          setTimeout(ping, 400);
        }
      });
      req.setTimeout(2000, () => req.destroy());
    }
    ping();
  });
}

function startDjangoServer(port) {
  ensureLogDir();
  const pythonExe = findPythonExecutable();
  const launcherPath = path.join(__dirname, "launcher.py");
  const localVenvSitePackages = path.join(PROJECT_ROOT, ".venv", "Lib", "site-packages");
  const extraPyPath = [PROJECT_ROOT, localVenvSitePackages]
    .filter((p) => fs.existsSync(p))
    .join(path.delimiter);

  const env = {
    ...process.env,
    PYTHONUNBUFFERED: "1",
    PYTHONPATH: process.env.PYTHONPATH
      ? `${extraPyPath}${path.delimiter}${process.env.PYTHONPATH}`
      : extraPyPath,
    DG_PORT: String(port),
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
    // Already exited
  }
  djangoProcess = null;
}

app.whenReady().then(async () => {
  try {
    createSplashWindow();
    const envVars = readEnvFile(path.join(PROJECT_ROOT, ".env"));
    const remoteUrl = process.env.DG_WEB_URL || envVars.DG_WEB_URL;

    if (remoteUrl) {
      await waitForServer(remoteUrl, 15000);
      createMainWindow(remoteUrl);
    } else {
      serverPort = await getFreePort();
      startDjangoServer(serverPort);
      const localUrl = `http://127.0.0.1:${serverPort}/authentication/sign_in/`;
      await waitForServer(localUrl, 45000);
      createMainWindow(localUrl);
    }
  } catch (err) {
    if (splashWindow && !splashWindow.isDestroyed()) splashWindow.close();
    dialog.showErrorBox(
      "Startup Failed",
      `Could not start Dooars Granthika.\n\n${err.message}\n\nLog: ${LOG_PATH}`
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
