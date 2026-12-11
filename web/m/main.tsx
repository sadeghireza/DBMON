import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { MobileApp } from "./app";
import "./mobile.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <MobileApp />
  </StrictMode>,
);

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/m/sw.js", { scope: "/m/" }).catch(() => {
      // The app still works without the service worker. Push stays off.
    });
  });
}
