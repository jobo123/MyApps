import { useEffect, useState } from 'react';
import { ShieldCheck, X } from 'lucide-react';
import type { TriagedMessage } from '../types/triage';

const AVAILABLE_OVERRIDE_LABELS = [
  'INBOX',
  'STARRED',
  'Triage/Actionable',
  'Triage/Alerts-Logs',
  'Triage/Recruiter-Career',
  'Triage/Receipts-Finance',
  'Triage/Newsletter-Promo',
  'Triage/P1-Urgent',
  'Triage/Review-Spam',
  'Triage/Needs-Review',
  'SPAM',
];

interface MessageDrawerProps {
  message: TriagedMessage | null;
  onClose: () => void;
  onApplyOverride: (messageId: string, labels: string[]) => Promise<void>;
  busy: boolean;
}

export function MessageDrawer({
  message,
  onClose,
  onApplyOverride,
  busy,
}: MessageDrawerProps) {
  const [selectedLabels, setSelectedLabels] = useState<string[]>([]);

  useEffect(() => {
    if (message) {
      setSelectedLabels(message.gmail_label_ids);
    }
  }, [message]);

  if (!message) return null;

  const toggleLabel = (lbl: string) => {
    setSelectedLabels((prev) =>
      prev.includes(lbl) ? prev.filter((item) => item !== lbl) : [...prev, lbl]
    );
  };

  return (
    <div className="fixed inset-0 z-40 flex justify-end bg-slate-900/30">
      <div className="flex h-full w-full max-w-2xl flex-col border-l border-slate-200 bg-white shadow-xl">
        <div className="flex items-start justify-between gap-4 border-b border-slate-200 px-6 py-4">
          <div className="min-w-0">
            <div className="flex items-center gap-2 text-xs text-slate-500 font-mono">
              <span>{message.message_id}</span>
              <span aria-hidden="true">·</span>
              <span>thread {message.thread_id}</span>
              {message.received_at && (
                <>
                  <span aria-hidden="true">·</span>
                  <span>{new Date(message.received_at).toLocaleString()}</span>
                </>
              )}
            </div>
            <h2 className="mt-1 text-base font-semibold text-slate-900 break-words">
              {message.subject}
            </h2>
            <p className="mt-0.5 text-xs text-slate-600 truncate">{message.sender}</p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-md p-1.5 text-slate-400 hover:bg-slate-100 hover:text-slate-700 shrink-0"
            aria-label="Close message inspector"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="flex-1 overflow-y-auto px-6 py-5 space-y-6">
          {/* Classification & Policy Summary */}
          <section className="space-y-3">
            <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
              Classification &amp; Policy Decision
            </h3>
            {message.classification ? (
              <div className="border border-slate-200 rounded-md divide-y divide-slate-200">
                <div className="grid grid-cols-4 gap-4 px-4 py-3 text-xs">
                  <div>
                    <div className="text-slate-500">Type</div>
                    <div className="mt-0.5 font-medium text-slate-900">
                      {message.classification.email_type}
                    </div>
                  </div>
                  <div>
                    <div className="text-slate-500">Priority</div>
                    <div className="mt-0.5 font-mono font-medium text-slate-900">
                      {message.classification.priority}
                    </div>
                  </div>
                  <div>
                    <div className="text-slate-500">Confidence</div>
                    <div className="mt-0.5 font-mono font-medium tabular-nums text-slate-900">
                      {message.classification.confidence.toFixed(2)}
                    </div>
                  </div>
                  <div>
                    <div className="text-slate-500">Engine</div>
                    <div className="mt-0.5 font-mono text-slate-900">
                      {message.classification.source === 'rule'
                        ? `rule:${message.classification.rule_name}`
                        : message.classification.model_version}
                    </div>
                  </div>
                </div>
                <div className="px-4 py-3 text-xs text-slate-700">
                  <span className="font-medium text-slate-900">Rationale: </span>
                  {message.classification.rationale}
                </div>
                {message.latest_action && (
                  <div className="px-4 py-3 text-xs flex flex-wrap items-center justify-between gap-2 bg-slate-50">
                    <div>
                      <span className="font-medium text-slate-900">
                        {message.latest_action.mode === 'dry_run' ? 'Dry-Run Plan: ' : 'Live Action: '}
                      </span>
                      <span className="font-mono text-slate-700">
                        {message.latest_action.applied_action}
                      </span>
                    </div>
                    <div className="font-mono text-slate-600">
                      +{message.latest_action.labels_added.join(', ') || 'none'}{' '}
                      {message.latest_action.labels_removed.length > 0 &&
                        `· -${message.latest_action.labels_removed.join(', ')}`}
                    </div>
                  </div>
                )}
              </div>
            ) : (
              <p className="text-xs text-slate-500 border border-slate-200 rounded-md px-4 py-3">
                Not yet classified. Run Stage 2 (Rules &amp; Gemini Classify).
              </p>
            )}
          </section>

          {/* Sanitized Body & PII Redaction */}
          <section className="space-y-2">
            <div className="flex items-center justify-between">
              <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                PII-Scrubbed Plain Text (Stored in DuckDB)
              </h3>
              <div className="flex items-center gap-1.5 text-xs text-slate-600">
                <ShieldCheck className="h-3.5 w-3.5 text-emerald-700" />
                <span className="tabular-nums">
                  {message.pii_redactions_count} redaction(s)
                  {message.pii_types.length > 0 ? ` · ${message.pii_types.join(', ')}` : ''}
                </span>
              </div>
            </div>
            <pre className="whitespace-pre-wrap rounded-md border border-slate-200 bg-slate-50 p-4 text-xs leading-relaxed text-slate-800 font-mono">
              {message.cleaned_body || '(Empty body)'}
            </pre>
          </section>

          {/* Extracted Safe Headers */}
          <section className="space-y-2">
            <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
              Sanitized Routing Headers
            </h3>
            <div className="rounded-md border border-slate-200 divide-y divide-slate-100 text-xs">
              {Object.entries(message.raw_headers).map(([k, v]) => (
                <div key={k} className="grid grid-cols-3 gap-3 px-3 py-2">
                  <span className="font-mono text-slate-500 truncate">{k}</span>
                  <span className="col-span-2 font-mono text-slate-800 break-all">{v}</span>
                </div>
              ))}
            </div>
          </section>

          {/* Human Override Feedback Loop */}
          <section className="space-y-3 border-t border-slate-200 pt-5">
            <div className="flex items-center justify-between">
              <div>
                <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                  Human-Override Feedback Loop
                </h3>
                <p className="text-xs text-slate-500 mt-0.5">
                  Adjust observed Gmail labels to record a human correction in DuckDB feedback logs.
                </p>
              </div>
            </div>

            <div className="flex flex-wrap gap-2">
              {AVAILABLE_OVERRIDE_LABELS.map((lbl) => {
                const active = selectedLabels.includes(lbl);
                return (
                  <button
                    key={lbl}
                    type="button"
                    onClick={() => toggleLabel(lbl)}
                    className={`rounded-md border px-2.5 py-1 text-xs font-mono transition-colors ${
                      active
                        ? 'border-slate-900 bg-slate-900 text-white'
                        : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
                    }`}
                  >
                    {lbl}
                  </button>
                );
              })}
            </div>

            <div className="flex items-center justify-between pt-2">
              <span className="text-xs text-slate-500 font-mono">
                Current: {message.gmail_label_ids.join(', ') || 'none'}
              </span>
              <button
                type="button"
                disabled={busy || selectedLabels.length === 0}
                onClick={() => onApplyOverride(message.message_id, selectedLabels)}
                className="rounded-md bg-slate-900 px-4 py-2 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50 whitespace-nowrap"
              >
                {busy ? 'Saving Override...' : 'Save Label Override'}
              </button>
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}
