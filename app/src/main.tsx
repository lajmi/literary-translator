// Fonts are bundled from node_modules (no CDN): Amiri for Arabic literary text and
// titles, IBM Plex Sans Arabic for the interface, Source Serif 4 for English source.
import "@fontsource/amiri/400.css";
import "@fontsource/amiri/700.css";
import "@fontsource/ibm-plex-sans-arabic/400.css";
import "@fontsource/ibm-plex-sans-arabic/500.css";
import "@fontsource/ibm-plex-sans-arabic/600.css";
import "@fontsource/ibm-plex-sans-arabic/700.css";
import "@fontsource/source-serif-4/400.css";
import "@fontsource/source-serif-4/600.css";
import "./styles.css";
import "./i18n"; // sets the page language and direction before anything renders

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React from "react";
import ReactDOM from "react-dom/client";
import { createHashRouter, RouterProvider } from "react-router";
import Boot from "./components/Boot";
import Layout from "./components/Layout";
import { ToastProvider } from "./components/Toast";
import { LanguageRoot } from "./i18n";
import AlignPage from "./pages/AlignPage";
import EditorPage, { EditorIndex } from "./pages/EditorPage";
import MemoryPage, { MemoryIndex } from "./pages/MemoryPage";
import NewChapterPage from "./pages/NewChapterPage";
import ProjectPage from "./pages/ProjectPage";
import ProjectsPage from "./pages/ProjectsPage";
import SettingsPage from "./pages/SettingsPage";
import SetupPage from "./pages/SetupPage";

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: false, staleTime: 5_000 } },
});

// Hash routing: works the same with the dev server and Tauri's custom protocol.
const router = createHashRouter([
  { path: "/setup", element: <SetupPage /> },
  {
    element: <Layout />,
    children: [
      { path: "/", element: <ProjectsPage /> },
      { path: "/projects/:projectId", element: <ProjectPage /> },
      { path: "/projects/:projectId/chapters/new", element: <NewChapterPage /> },
      { path: "/editor", element: <EditorIndex /> },
      { path: "/editor/:projectId/:chapterId?", element: <EditorPage /> },
      { path: "/align/:projectId/:chapterId", element: <AlignPage /> },
      { path: "/memory", element: <MemoryIndex /> },
      { path: "/memory/:projectId", element: <MemoryPage /> },
      { path: "/settings", element: <SettingsPage /> },
    ],
  },
]);

ReactDOM.createRoot(document.getElementById("root") as HTMLElement).render(
  <React.StrictMode>
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <Boot>
          <LanguageRoot>
            <RouterProvider router={router} />
          </LanguageRoot>
        </Boot>
      </ToastProvider>
    </QueryClientProvider>
  </React.StrictMode>,
);
