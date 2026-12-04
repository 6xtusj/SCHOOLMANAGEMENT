import React, { useState } from "react";
import { Link } from "react-router-dom";
import { base44 } from "@/api/base44Client";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Fingerprint, LogIn, Mail, Lock, Loader2 } from "lucide-react";
import AuthLayout from "@/components/AuthLayout";
import GoogleIcon from "@/components/GoogleIcon";
import { safeReturnTo } from "@/lib/authReturnTo";
import { signInWithPasskey } from "@/lib/passkeys";

export default function Login() {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [mfaChallenge, setMfaChallenge] = useState(null);
  const [mfaCode, setMfaCode] = useState("");
  const [localMfaCode, setLocalMfaCode] = useState("");
  const supportsPasskey = typeof window !== "undefined"
    && window.isSecureContext
    && !!window.PublicKeyCredential
    && !!navigator.credentials;
  // Post-login destination (e.g. the MCP OAuth consent page sends users here
  // with returnTo so the grant flow can resume). Same-origin paths only.
  const returnTo = safeReturnTo('/workspace');

  const handleSubmit = async (e) => {
    e.preventDefault();
    setError("");
    setLoading(true);
    try {
      const result = await base44.auth.loginViaEmailPassword(email, password);
      if (result?.mfa_required) {
        setMfaChallenge(result);
        setLocalMfaCode(result.local_mfa_code || "");
        setMfaCode("");
        return;
      }
      window.location.href = returnTo;
    } catch (err) {
      setError(err.message || "Invalid email or password");
    } finally {
      setLoading(false);
    }
  };

  const handlePasskey = async () => {
    setError("");
    setLoading(true);
    try {
      const result = await signInWithPasskey();
      if (result?.mfa_required) {
        setMfaChallenge(result);
        setLocalMfaCode(result.local_mfa_code || "");
        setMfaCode("");
        return;
      }
      window.location.href = returnTo;
    } catch (err) {
      setError(err.message || "Passkey sign-in failed. Use your email and password instead.");
    } finally {
      setLoading(false);
    }
  };

  const handleMfaVerify = async (e) => {
    e.preventDefault();
    setError("");
    setLoading(true);
    try {
      await base44.auth.verifyLoginOtp(mfaChallenge.challenge_id, mfaCode);
      window.location.href = returnTo;
    } catch (err) {
      setError(err.message || "The sign-in code is invalid or expired.");
    } finally {
      setLoading(false);
    }
  };

  const handleMfaResend = async () => {
    setError("");
    setLoading(true);
    try {
      const result = await base44.auth.resendLoginOtp(mfaChallenge.challenge_id);
      setLocalMfaCode(result.local_mfa_code || "");
      setMfaCode("");
    } catch (err) {
      setError(err.message || "Could not resend the sign-in code.");
    } finally {
      setLoading(false);
    }
  };

  const handleGoogle = () => {
    base44.auth.loginWithProvider("google", returnTo);
  };

  return (
    <AuthLayout
      icon={LogIn}
      title="Welcome back"
      subtitle="Log in to your account"
      footer={
        <>
          Don't have an account?{" "}
          <Link
            to={"/register" + (returnTo !== "/" ? "?returnTo=" + encodeURIComponent(returnTo) : "")}
            className="text-primary font-medium hover:underline"
          >
            Create an account
          </Link>
        </>
      }
    >
      <Button
        variant="outline"
        className="w-full h-12 text-sm font-medium mb-6"
        onClick={handleGoogle}
        disabled
        title="Google sign-in is not configured in standalone mode"
      >
        <GoogleIcon className="w-5 h-5 mr-2" />
        Continue with Google
      </Button>

      <div className="relative mb-6">
        <div className="absolute inset-0 flex items-center">
          <div className="w-full border-t border-border" />
        </div>
        <div className="relative flex justify-center text-xs uppercase">
          <span className="bg-card px-3 text-muted-foreground">or</span>
        </div>
      </div>

      {supportsPasskey && !mfaChallenge && (
        <div className="mb-5">
          <Button type="button" variant="outline" className="h-12 w-full font-medium" onClick={handlePasskey} disabled={loading}>
            {loading ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Fingerprint className="mr-2 h-4 w-4" />}
            Continue with a passkey
          </Button>
          <p className="mt-2 text-center text-xs text-muted-foreground">Use your device’s Face ID, fingerprint, or passcode.</p>
        </div>
      )}

      {error && (
        <div className="mb-4 p-3 rounded-lg bg-destructive/10 text-destructive text-sm">
          {error}
        </div>
      )}

      {mfaChallenge ? (
        <form onSubmit={handleMfaVerify} className="space-y-4">
          <p className="text-sm text-muted-foreground">A sign-in code was sent to {mfaChallenge.email_hint}. Enter it to continue.</p>
          {localMfaCode && <p role="status" className="rounded-md border p-3 text-sm">Local development code: <strong>{localMfaCode}</strong></p>}
          <div className="space-y-2">
            <Label htmlFor="mfa-code">Six-digit email code</Label>
            <Input
              id="mfa-code"
              type="text"
              inputMode="numeric"
              autoComplete="one-time-code"
              pattern="[0-9]{6}"
              maxLength={6}
              value={mfaCode}
              onChange={(e) => setMfaCode(e.target.value.replace(/\D/g, "").slice(0, 6))}
              autoFocus
              required
            />
          </div>
          <Button type="submit" className="w-full h-12 font-medium" disabled={loading || mfaCode.length !== 6}>
            {loading ? "Verifying…" : "Verify and sign in"}
          </Button>
          <div className="flex justify-between gap-3 text-sm">
            <button type="button" className="text-primary hover:underline" onClick={handleMfaResend} disabled={loading}>Resend code</button>
            <button type="button" className="text-muted-foreground hover:underline" onClick={() => { setMfaChallenge(null); setMfaCode(""); setLocalMfaCode(""); setError(""); }}>Use another account</button>
          </div>
        </form>
      ) : <form onSubmit={handleSubmit} className="space-y-4">
        <div className="space-y-2">
          <Label htmlFor="email">Email</Label>
          <div className="relative">
            <Mail className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-muted-foreground" aria-hidden="true" />
            <Input
              id="email"
              type="email"
              autoComplete="email"
              autoFocus
              placeholder="you@example.com"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              className="pl-10 h-12"
              required
            />
          </div>
        </div>
        <div className="space-y-2">
          <div className="flex items-center justify-between">
            <Label htmlFor="password">Password</Label>
            <Link to="/forgot-password" className="text-xs text-primary hover:underline">
              Forgot password?
            </Link>
          </div>
          <div className="relative">
            <Lock className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-muted-foreground" aria-hidden="true" />
            <Input
              id="password"
              type="password"
              autoComplete="current-password"
              placeholder="••••••••"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="pl-10 h-12"
              required
            />
          </div>
        </div>
        <Button type="submit" className="w-full h-12 font-medium" disabled={loading}>
          {loading ? (
            <>
              <Loader2 className="w-4 h-4 mr-2 animate-spin" />
              Logging in...
            </>
          ) : (
            "Log in"
          )}
        </Button>
      </form>}
    </AuthLayout>
  );
}
