export default function HomePage() {
  return (
    <main className="mx-auto flex min-h-screen max-w-2xl flex-col justify-center gap-6 px-6">
      <p className="text-xs font-semibold uppercase tracking-[0.2em] text-emerald-400">LedgerOps</p>
      <h1 className="text-4xl font-semibold tracking-tight">
        Document workflow for accounting firms
      </h1>
      <p className="text-slate-400">
        Intake, classify, validate and approve financial documents with a complete audit trail.
      </p>
      <p className="text-sm text-slate-500">
        Foundation scaffold. API health at <code className="text-slate-300">/health</code>.
      </p>
    </main>
  );
}
