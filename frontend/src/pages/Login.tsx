// Login gate pages: the sign-in screen and the forced change-password screen.
// Every visible string comes from the locale files (Requirements 1.2-1.5, 2.6, 5.5, 7.2, 7.4, 27.4).
import { useEffect, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { Icon } from "../components/Icon";
import { SUPPORTED_LANGUAGES, isLanguage, useLanguage, useT } from "../i18n";
import type { TFunction } from "../i18n";
import { ApiError, changePassword, getPublicInfo, login } from "../services/api";
import type { Me, PublicInfo } from "../services/api";

export const PASSWORD_MIN = 10;
export const PASSWORD_MAX = 128;
export const BOOTSTRAP_COMMAND = "python -m app.cli create-admin";

function minutesFrom(e: ApiError): number {
  const m = Number(e.data?.retry_after_minutes);
  return Number.isFinite(m) && m > 0 ? Math.ceil(m) : 1;
}

/** Map a sign-in failure to one translated message. Bad credentials always get the same text. */
export function loginErrorMessage(e: unknown, t: TFunction): string {
  if (e instanceof ApiError) {
    if (e.status === 423) return t("login.locked", { minutes: minutesFrom(e) });
    if (e.status === 429) return t("login.rateLimited", { minutes: minutesFrom(e) });
    if (e.status === 401 || e.status === 422) return t("login.invalidCredentials");
    if (e.status === 0) return t("login.networkError");
    return t("common.error");
  }
  // fetch rejects with a TypeError when the server cannot be reached.
  return t("login.networkError");
}

export function LanguageSelect() {
  const t = useT();
  const { language, setLanguage } = useLanguage();
  return (
    <label className="row small">
      <span>{t("language.label")}</span>
      <select value={language} onChange={(e) => isLanguage(e.target.value) && setLanguage(e.target.value)}
        data-testid="language-select">
        {SUPPORTED_LANGUAGES.map((l) => <option key={l} value={l}>{t(`language.${l}`)}</option>)}
      </select>
    </label>
  );
}

function PasswordInput({ id, label, value, onChange, autoComplete, disabled }: {
  id: string; label: string; value: string; onChange: (v: string) => void; autoComplete: string; disabled?: boolean;
}) {
  const t = useT();
  const [shown, setShown] = useState(false);
  return (
    <div className="login-field">
      <label htmlFor={id}>{label}</label>
      <div className="row login-password">
        <input id={id} type={shown ? "text" : "password"} value={value} autoComplete={autoComplete} required
          disabled={disabled} maxLength={1024} onChange={(e) => onChange(e.target.value)} />
        <button type="button" onClick={() => setShown((s) => !s)} aria-pressed={shown} aria-controls={id}>
          {shown ? t("login.hidePassword") : t("login.showPassword")}
        </button>
      </div>
    </div>
  );
}

function LoginShell({ children }: { children: ReactNode }) {
  const t = useT();
  return (
    <main className="login-page">
      <div className="card login-card col">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <div className="brand">
            <div className="brand-mark"><Icon name="biotech" className="lg" /></div>
            <h1 className="brand-title login-title">{t("app.title")}</h1>
          </div>
        </div>
        <LanguageSelect />
        {children}
        <p className="small muted login-notice" data-testid="medical-notice">{t("app.notice")}</p>
      </div>
    </main>
  );
}

export default function LoginPage({ onSignedIn, initialMessage }: {
  onSignedIn: (user: Me) => void;
  /** Translation key shown above the form, e.g. after a session expired or the backend was unreachable. */
  initialMessage?: string;
}) {
  const t = useT();
  const [identifier, setIdentifier] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const [info, setInfo] = useState<PublicInfo>();

  useEffect(() => {
    let live = true;
    getPublicInfo().then((i) => live && setInfo(i)).catch(() => undefined);
    return () => { live = false; };
  }, []);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(undefined);
    try {
      const res = await login(identifier.trim(), password);
      setPassword("");
      onSignedIn({ ...res.user, must_change_password: res.must_change_password });
    } catch (err) {
      setError(loginErrorMessage(err, t));
      setBusy(false);
    }
  };

  return (
    <LoginShell>
      <div className="col" style={{ gap: 2 }}>
        <h2 style={{ margin: 0 }}>{t("login.title")}</h2>
        <p className="card-sub">{t("login.subtitle")}</p>
      </div>
      {initialMessage && !error && <div className="banner warn" role="alert">{t(initialMessage)}</div>}
      {info?.bootstrap_required && (
        <div className="banner warn col" style={{ gap: 4 }} data-testid="bootstrap-help">
          <strong>{t("login.bootstrapTitle")}</strong>
          <span>{t("login.bootstrapBody")}</span>
          <code className="mono">{BOOTSTRAP_COMMAND}</code>
          <span>{t("login.bootstrapAlt")}</span>
        </div>
      )}
      <form className="col" onSubmit={submit} noValidate={false}>
        <div className="login-field">
          <label htmlFor="login-identifier">{t("login.identifier")}</label>
          <input id="login-identifier" type="text" value={identifier} autoComplete="username" required
            disabled={busy} maxLength={1024} onChange={(e) => setIdentifier(e.target.value)} />
        </div>
        <PasswordInput id="login-password" label={t("login.password")} value={password} onChange={setPassword}
          autoComplete="current-password" disabled={busy} />
        {error && <div className="banner danger" role="alert">{error}</div>}
        <button type="submit" className="primary" disabled={busy || !identifier.trim() || !password} aria-busy={busy}>
          {busy ? t("login.signingIn") : t("login.submit")}
        </button>
      </form>
    </LoginShell>
  );
}

/** Shown instead of the app while the must-change-password flag is set (Requirement 2.6). */
export function ChangePasswordPage({ user, onChanged, onLogout }: {
  user: Me; onChanged: (user: Me) => void; onLogout: () => void;
}) {
  const t = useT();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (busy) return;
    if (next.length < PASSWORD_MIN || next.length > PASSWORD_MAX) {
      setError(t("login.passwordRules", { min: PASSWORD_MIN, max: PASSWORD_MAX }));
      return;
    }
    if (next !== confirm) {
      setError(t("login.passwordMismatch"));
      return;
    }
    setBusy(true);
    setError(undefined);
    try {
      const res = await changePassword(current, next);
      onChanged(res.user);
    } catch (err) {
      const status = err instanceof ApiError ? err.status : 0;
      setError(status === 403 ? t("login.wrongCurrentPassword")
        : status === 422 ? t("login.passwordRules", { min: PASSWORD_MIN, max: PASSWORD_MAX })
        : status === 0 ? t("login.networkError") : t("common.error"));
      setBusy(false);
    }
  };

  return (
    <LoginShell>
      <div className="col" style={{ gap: 2 }}>
        <h2 style={{ margin: 0 }}>{t("login.changePasswordTitle")}</h2>
        <p className="card-sub">{t("nav.signedInAs", { username: user.username })}</p>
      </div>
      <div className="banner warn" role="status">{t("login.mustChange")}</div>
      <form className="col" onSubmit={submit}>
        <PasswordInput id="cp-current" label={t("login.currentPassword")} value={current} onChange={setCurrent}
          autoComplete="current-password" disabled={busy} />
        <PasswordInput id="cp-new" label={t("login.newPassword")} value={next} onChange={setNext}
          autoComplete="new-password" disabled={busy} />
        <PasswordInput id="cp-confirm" label={t("login.confirmPassword")} value={confirm} onChange={setConfirm}
          autoComplete="new-password" disabled={busy} />
        <p className="small muted" style={{ margin: 0 }}>{t("login.passwordRules", { min: PASSWORD_MIN, max: PASSWORD_MAX })}</p>
        {error && <div className="banner danger" role="alert">{error}</div>}
        <div className="row">
          <button type="submit" className="primary" disabled={busy || !current || !next || !confirm} aria-busy={busy}>
            {busy ? t("login.changingPassword") : t("login.changePasswordTitle")}
          </button>
          <span className="spacer" />
          <button type="button" onClick={onLogout}>{t("nav.logout")}</button>
        </div>
      </form>
    </LoginShell>
  );
}
