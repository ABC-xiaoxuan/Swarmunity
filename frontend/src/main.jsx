import React from "react";
import { createRoot } from "react-dom/client";
import "katex/dist/katex.min.css";
import App from "./App";
import { AppErrorBoundary } from "./components/AppErrorBoundary";
import { tr } from "./i18n";
import "./styles.css";

const Chatgroup = React.lazy(() => import("./components/Chatgroup"));
const groupRoom = new URLSearchParams(window.location.search).get("chatgroup");

createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <AppErrorBoundary>
      {groupRoom === null ? <App /> : (
        <React.Suspense fallback={<p role="status" style={{ padding: 24, textAlign: "center" }}>{tr("正在载入多 Agent 群聊…", "Loading Multi-Agent Rooms…")}</p>}>
          <Chatgroup initialRoom={groupRoom} />
        </React.Suspense>
      )}
    </AppErrorBoundary>
  </React.StrictMode>
);
