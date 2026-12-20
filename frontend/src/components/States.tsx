export function Loading({ what = "data" }: { what?: string }) {
  return <div className="empty">Loading {what}…</div>;
}

export function ErrorBox({ error }: { error?: Error }) {
  if (!error) return null;
  return (
    <div className="banner danger" role="alert">
      Backend unreachable or request failed: {error.message}. Values shown may be out of date.
    </div>
  );
}

export function Empty({ children }: { children: React.ReactNode }) {
  return <div className="empty">{children}</div>;
}
