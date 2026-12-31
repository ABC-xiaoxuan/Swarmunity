import React from "react";
import { createRoot } from "react-dom/client";
import "katex/dist/katex.min.css";
import App from "./App";
import { AppErrorBoundary } from "./components/AppErrorBoundary";
import { E2eeShell } from "./components/E2eeShell";
import { clearCustomUiPending, hasCachedCustomUi, preloadCustomUi } from "./customUi";
import { isTrustedE2eeShell } from "./e2ee";
import { tr } from "./i18n";
import { tryRedirectToLocalWorkbench } from "./localProbe";
import "./styles.css";

const Chatgroup = React.lazy(() => import("./components/Chatgroup"));
const CollabRoomView = React.lazy(() => import("./components/CollabRoomView"));
const searchParams = new URLSearchParams(window.location.search);
if (searchParams.has("fresh")) {
  try {
    const cleanUrl = new URL(window.location.href);
    cleanUrl.searchParams.delete("fresh");
    window.history.replaceState(null, "", cleanUrl.toString());
  } catch (_) {}
}
const groupRoom = searchParams.get("chatgroup");
const collabRoom = searchParams.get("collab_room");
const collabRelay = searchParams.get("relay") || "";
const pluginOnly = searchParams.has("plugin_only");

async function bootstrap() {
  const e2eeMode = isTrustedE2eeShell();
  if (!e2eeMode) {
    const redirected = await tryRedirectToLocalWorkbench();
    if (redirected) return;
  }
  if (!e2eeMode && groupRoom === null && !collabRoom && !pluginOnly) {
    const preload = preloadCustomUi();
    // Only wait briefly before first mount when user already has an enabled custom_ui cached.
    // Users without custom_ui (or in ?safe=1) mount synchronously with 0ms added latency.
    if (hasCachedCustomUi()) {
      await Promise.race([preload, new Promise((resolve) => setTimeout(resolve, 450))]);
    }
  } else {
    clearCustomUiPending();
  }

  const content =
    groupRoom !== null ? (
      <React.Suspense
        fallback={
          <p role="status" style={{ padding: 24, textAlign: "center" }}>
            {tr("正在载入多 Agent 群聊…", "Loading Multi-Agent Rooms…")}
          </p>
        }
      >
        <Chatgroup initialRoom={groupRoom} />
      </React.Suspense>
    ) : collabRoom ? (
      <React.Suspense
        fallback={
          <p role="status" style={{ padding: 24, textAlign: "center" }}>
            {tr("正在载入协作 Session…", "Loading Collab Session…")}
          </p>
        }
      >
        <CollabRoomView token={collabRoom} relay={collabRelay} />
      </React.Suspense>
    ) : (
      <App />
    );

  createRoot(document.getElementById("root")).render(
    <React.StrictMode>
      <AppErrorBoundary>{e2eeMode ? <E2eeShell>{content}</E2eeShell> : content}</AppErrorBoundary>
    </React.StrictMode>
  );
}

bootstrap();
