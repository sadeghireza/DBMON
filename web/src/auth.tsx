import { useState } from "react";
import { ApiError, login, setCsrfToken, type Session } from "./api";

export function LoginScreen({ onLoggedIn }: { onLoggedIn: (session: Session) => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [needCode, setNeedCode] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async () => {
    setBusy(true);
    setError(null);
    try {
      const result = await login(username.trim(), password, needCode ? code.trim() : undefined);
      if (result.totp_required) {
        setNeedCode(true);
        return;
      }
      if (!result.csrf_token || !result.username) {
        setError("The server did not start a session.");
        return;
      }
      setCsrfToken(result.csrf_token);
      onLoggedIn({
        username: result.username,
        csrf_token: result.csrf_token,
        totp_enabled: Boolean(result.totp_enabled),
      });
    } catch (failure) {
      setError(
        failure instanceof ApiError ? failure.message : failure instanceof Error ? failure.message : String(failure),
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <main className="login-page">
      <section className="login-intro" aria-labelledby="login-intro-title" dir="rtl" lang="fa">
        <p className="login-intro__eyebrow">
          <span className="login-intro__mark">DBMON</span>
          <span className="login-intro__eyebrow-text">DATABASE BACKUP AND MONITORING</span>
        </p>
        <h2 className="login-intro__title" id="login-intro-title">
          پشتیبان‌گیری و پایش پایگاه‌داده
        </h2>
        <p className="login-intro__lead">
          نسخهٔ پشتیبان بگیرید، بازیابی را آزمایش کنید و وضعیت هر پایگاه‌داده را یکجا ببینید.
        </p>
        <ul className="login-intro__points">
          <li>پشتیبان رمزنگاری‌شده با زمان‌بندی، و مسیر دوم روی سرور دیگر</li>
          <li>پشتیبانی از PostgreSQL، MySQL/MariaDB، SQL Server، Oracle RMAN و MongoDB</li>
          <li>لاگ کامل تغییر تنظیمات با مقدار قبل و بعد و دسترسی نقش‌محور</li>
        </ul>
        <p className="login-intro__footer">
          ورود فقط با حساب ساختهٔ سوپر ادمین، رمز دومرحله‌ای و تأیید دستگاه
        </p>
      </section>
      <div className="login-form">
        <section className="panel login-card">
          <h3>Sign in</h3>
          <p className="panel-hint">
            {needCode
              ? "Enter the 6-digit code from your authenticator app."
              : "One operator account. The session ends after 12 hours."}
          </p>
          {error && <p className="error">{error}</p>}
          <form
            onSubmit={(event) => {
              event.preventDefault();
              void submit();
            }}
          >
            <div className="grid">
              <div className="field wide">
                <label>
                  <span className="label">User</span>
                  <input
                    autoComplete="username"
                    value={username}
                    onChange={(event) => setUsername(event.target.value)}
                  />
                </label>
              </div>
              <div className="field wide">
                <label>
                  <span className="label">Password</span>
                  <input
                    type="password"
                    autoComplete="current-password"
                    value={password}
                    onChange={(event) => setPassword(event.target.value)}
                  />
                </label>
              </div>
              {needCode && (
                <div className="field wide">
                  <label>
                    <span className="label">Code</span>
                    <input
                      inputMode="numeric"
                      autoComplete="one-time-code"
                      maxLength={6}
                      value={code}
                      onChange={(event) => setCode(event.target.value)}
                    />
                    <span className="hint">6 digits, no spaces.</span>
                  </label>
                </div>
              )}
            </div>
            <div className="editor-actions">
              <button type="submit" className="primary" disabled={busy}>
                {busy ? "Checking…" : needCode ? "Verify code" : "Sign in"}
              </button>
            </div>
          </form>
        </section>
      </div>
    </main>
  );
}
