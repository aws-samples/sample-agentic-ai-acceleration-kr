interface KpiCardProps {
  label: string;
  value: string;
  /** e.g. "전월 대비 +4.2%" */
  note?: string;
  tone?: "good" | "bad" | "plain";
}

const TONE = { good: "text-emerald-700", bad: "text-rose-700", plain: "text-slate-600" };

export function KpiCard({ label, value, note, tone = "plain" }: KpiCardProps) {
  return (
    <section className="rounded-lg border border-slate-200 bg-white p-4">
      <h2 className="text-sm text-slate-600">{label}</h2>
      <p className="mt-1 text-2xl font-semibold tabular-nums text-slate-900">{value}</p>
      {note && <p className={`mt-1 text-sm ${TONE[tone]}`}>{note}</p>}
    </section>
  );
}
