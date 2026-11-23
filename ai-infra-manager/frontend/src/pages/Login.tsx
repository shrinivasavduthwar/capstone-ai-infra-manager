import { useState, type FormEvent } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { Button, Logo } from "@/components/ui";
import { COPY } from "@/copy/strings";
import { useAuth } from "@/lib/auth";

export default function Login() {
  const { me, login } = useAuth();
  const nav = useNavigate();
  const loc = useLocation() as { state?: { from?: string } };
  const [u, setU] = useState("");
  const [p, setP] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  if (me) return <Navigate to={loc.state?.from ?? "/"} replace />;

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setErr(null);
    try {
      await login(u, p);
      nav(loc.state?.from ?? "/", { replace: true });
    } catch (x) {
      setErr((x as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const input = "t-body mt-1 h-10 w-full rounded-[8px] border border-border-strong bg-surface px-3 text-text-1";
  return (
    <div className="grid h-full place-items-center bg-canvas px-4">
      <form onSubmit={submit} className="card w-full max-w-sm space-y-4 p-6">
        <div className="flex items-center gap-3">
          <Logo size={32} />
          <div>
            <div className="t-card text-text-1">{COPY.product}</div>
            <div className="t-cap text-text-3">{COPY.productSub}</div>
          </div>
        </div>
        <p className="t-body text-text-2">Viewers can see everything. Operators can also request changes; each one is confirmed and checked by the guardrails.</p>
        <label className="t-label block text-text-2">
          Username
          <input className={input} value={u} onChange={(e) => setU(e.target.value)} autoComplete="username" required />
        </label>
        <label className="t-label block text-text-2">
          Password
          <input type="password" className={input} value={p} onChange={(e) => setP(e.target.value)} autoComplete="current-password" required />
        </label>
        {err && <p className="t-body text-bad">{err}</p>}
        <Button type="submit" className="w-full" disabled={busy}>
          {busy ? "Signing in…" : "Sign in"}
        </Button>
      </form>
    </div>
  );
}
