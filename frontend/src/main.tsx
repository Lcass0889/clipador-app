import "@fontsource-variable/archivo/wdth.css";
import "./styles/app.css";
import "./styles/pages.css";
import "./styles/editor.css";
import "./styles/admin.css";
import "./styles/publishing.css";
import "./styles/insights.css";
import "./styles/stories.css";
import "./styles/desktop.css";
import "./styles/shell.css";

import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import { syncDesktopClass } from "./desktop";

syncDesktopClass();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
