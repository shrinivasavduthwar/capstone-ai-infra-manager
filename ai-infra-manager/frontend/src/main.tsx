import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import App from "./App";
import { AuthProvider } from "./lib/auth";
import "./index.css";

// theme before first paint (light by default; ?theme= for screenshots)
try {
  const t = new URLSearchParams(location.search).get("theme") ?? localStorage.getItem("stratus.theme");
  if (t === "dark") document.documentElement.classList.add("dark");
} catch {
  /* storage blocked */
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <BrowserRouter>
      <AuthProvider>
        <App />
      </AuthProvider>
    </BrowserRouter>
  </StrictMode>,
);
