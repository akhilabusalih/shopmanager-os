
  import { createRoot } from "react-dom/client";
  import App from "./app/App.tsx";
  import "./styles/index.css";

  document.documentElement.classList.toggle("dark", localStorage.getItem("shopmanager_dark") === "true");
  createRoot(document.getElementById("root")!).render(<App />);
  