import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import { Toaster } from "sonner";
import App from "./App";
import { ScriptProvider } from "./i18n/ScriptProvider";
import "./index.css";
import "./styles/admin-console.css";
import "./styles/admin-forms.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ScriptProvider>
      <BrowserRouter>
        <App />
        <Toaster richColors position="top-right" />
      </BrowserRouter>
    </ScriptProvider>
  </StrictMode>,
);
