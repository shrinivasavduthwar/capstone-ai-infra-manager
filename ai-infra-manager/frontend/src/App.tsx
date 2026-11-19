import { Navigate, Route, Routes } from "react-router-dom";
import AppShell from "./components/AppShell";
import { RequireAuth } from "./lib/auth";
import Login from "./pages/Login";
import { PAGES } from "./pages/registry";
import Directions from "./directions/Directions";

export default function App() {
  return (
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route
        path="/directions/:id"
        element={
          <RequireAuth>
            <Directions />
          </RequireAuth>
        }
      />
      <Route
        element={
          <RequireAuth>
            <AppShell />
          </RequireAuth>
        }
      >
        {PAGES.map((p) => (
          <Route key={p.path} path={p.path} element={<p.Component />} />
        ))}
      </Route>
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}
