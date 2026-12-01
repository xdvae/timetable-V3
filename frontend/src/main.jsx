import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./index.css";
import App from "./App.jsx";

// Wake the API immediately: on free hosting the backend sleeps when idle and
// takes ~30-60s to boot. Starting that now overlaps it with page load/login.
try {
  const base = (import.meta.env?.VITE_API_URL || "").replace(/\/+$/, "");
  fetch(`${base}/health`, { mode: "cors", cache: "no-store" }).catch(() => {});
} catch {
  /* ignore */
}

createRoot(document.getElementById("root")).render(
  <StrictMode>
    <App />
  </StrictMode>
);
