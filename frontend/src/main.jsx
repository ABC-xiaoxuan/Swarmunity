import React from "react";
import { createRoot } from "react-dom/client";
import "katex/dist/katex.min.css";
import App from "./App";
import { AppErrorBoundary } from "./components/AppErrorBoundary";
import "./styles.css";

const Chatgroup = React.lazy(() => import("./components/Chatgroup"));
const groupRoom = new URLSearchParams(window.location.search).get("chatgroup");

createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <AppErrorBoundary>
      {groupRoom === null ? <App /> : (
        <React.Suspense fallback={<p role="status">正在载入群聊…</p>}>
          <Chatgroup initialRoom={groupRoom} />
        </React.Suspense>
      )}
    </AppErrorBoundary>
  </React.StrictMode>
);
