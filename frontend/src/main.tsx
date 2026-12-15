import { lazy, Suspense } from 'react';
import { createRoot } from "react-dom/client";
import { WorkspaceApp } from './workspace/WorkspaceApp';
import '@fontsource-variable/geist';
import '@fontsource-variable/geist/wght-italic.css';
import '@fontsource-variable/newsreader';
import '@fontsource-variable/newsreader/wght-italic.css';
import './workspace/appearance';
import '@fontsource/ibm-plex-mono/400.css';
import "./index.css";

const root = document.getElementById("root");

if (!root) {
  throw new Error("Root element not found");
}

// One editor/socket lifecycle per mount; intentionally no StrictMode.
const showPoc = import.meta.env.DEV && /^\/poc\/?$/.test(location.pathname);
const Poc = showPoc ? lazy(() => import('./App')) : null;
createRoot(root).render(Poc ? <Suspense fallback={null}><Poc /></Suspense> : <WorkspaceApp />);
