(() => {
  "use strict";

  const login = document.querySelector("#login");
  const destination = login.href;
  const install = document.querySelector("#install");
  const installed = document.querySelector("#installed");
  const status = document.querySelector("#status");
  const dialog = document.querySelector("dialog");
  const standalone = matchMedia("(display-mode: standalone), (display-mode: window-controls-overlay)");
  const ios = /iPad|iPhone|iPod/.test(navigator.userAgent) ||
    (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  const android = /Android/.test(navigator.userAgent);
  const mobile = ios || android;
  const label = mobile ? "安装到主屏幕" : "安装到电脑";
  let promptEvent;
  let completed = false;
  let prompting = false;
  let notice = "";

  function isInstalled() {
    return completed || standalone.matches || navigator.standalone === true;
  }

  function render() {
    const offline = !navigator.onLine;
    if (offline) {
      login.removeAttribute("href");
      login.setAttribute("aria-disabled", "true");
    } else {
      login.href = destination;
      login.removeAttribute("aria-disabled");
    }
    const done = isInstalled();
    install.hidden = done;
    installed.hidden = !done;
    install.disabled = prompting || offline;
    if ((done || offline) && dialog.open) dialog.close();
    status.textContent = offline ? "当前离线，联网后即可继续。" : done ? "" : notice;
  }

  function showInstructions() {
    const steps = ios ? [
      "在 Safari 打开此页，轻点“分享”。",
      "选择“添加到主屏幕”，再轻点“添加”。"
    ] : android ? [
      "在 Chrome 打开此页，点右上角的菜单。",
      "选择“添加到主屏幕”或“安装应用”，按提示确认。"
    ] : [
      "在 Chrome 或 Edge 中打开此页。",
      "点击地址栏的安装图标，或在浏览器菜单中查找“安装此网站为应用”。",
      "使用 Mac 的 Safari 时，可在“文件”菜单选“添加到程序坞”。"
    ];
    document.querySelector("#instructions").replaceChildren(...steps.map(text => {
      const item = document.createElement("li");
      item.textContent = text;
      return item;
    }));
    dialog.showModal();
  }

  install.querySelector("span").textContent = label;
  document.querySelector("#help-title").textContent = label;
  document.querySelector("#close").addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", event => {
    if (event.target !== dialog) return;
    const { left, top, right, bottom } = dialog.getBoundingClientRect();
    if (event.clientX < left || event.clientX > right ||
        event.clientY < top || event.clientY > bottom) dialog.close();
  });

  window.addEventListener("beforeinstallprompt", event => {
    event.preventDefault();
    promptEvent = event;
    notice = "";
    render();
  });
  window.addEventListener("appinstalled", () => {
    completed = true;
    promptEvent = null;
    render();
  });
  install.addEventListener("click", async () => {
    if (prompting || isInstalled() || !navigator.onLine) return;
    if (!promptEvent) {
      showInstructions();
      return;
    }
    const request = promptEvent;
    promptEvent = null;
    prompting = true;
    notice = "";
    render();
    try {
      const response = await request.prompt();
      const choice = response || await request.userChoice;
      if (choice?.outcome === "accepted") notice = "已确认安装，请查看系统提示。";
    } catch {
      if (!isInstalled() && navigator.onLine) showInstructions();
    } finally {
      prompting = false;
      render();
    }
  });
  for (const event of ["online", "offline", "pageshow"]) window.addEventListener(event, render);
  standalone.addEventListener?.("change", render);
  render();

  // A static, resolution-independent line pattern below the actions.
  const canvas = document.querySelector("canvas");
  const ctx = canvas.getContext("2d");
  const dark = matchMedia("(prefers-color-scheme: dark)");
  function draw() {
    const { width, height } = canvas.getBoundingClientRect();
    if (!width || !height) return;
    const scale = Math.min(devicePixelRatio, 2);
    canvas.width = Math.round(width * scale);
    canvas.height = Math.round(height * scale);
    ctx.scale(scale, scale);
    ctx.lineWidth = .85;
    ctx.strokeStyle = dark.matches ? "rgba(232,187,103,.24)" : "rgba(177,128,47,.28)";
    for (let i = 0; i <= 24; i++) {
      const t = i / 24;
      ctx.beginPath();
      ctx.moveTo(0, height * (.17 + .78 * t));
      ctx.bezierCurveTo(width * .33, height * (1.03 - t), width * .5,
        height * (1.18 + .2 * t), width, height * (.08 + .85 * t));
      ctx.stroke();
    }
  }
  if (ctx && "ResizeObserver" in window) {
    new ResizeObserver(draw).observe(canvas);
    dark.addEventListener?.("change", draw);
  }
})();
