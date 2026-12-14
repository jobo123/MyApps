import { AlertTriangle, X } from 'lucide-react';
import type { TriagedMessage } from '../types/triage';

interface ConfirmLiveModalProps {
  isOpen: boolean;
  source: 'sandbox' | 'live';
  messages: TriagedMessage[];
  busy: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}

export function ConfirmLiveModal({
  isOpen,
  source,
  messages,
  busy,
  onConfirm,
  onCancel,
}: ConfirmLiveModalProps) {
  if (!isOpen) return null;

  const classified = messages.filter((m) => m.classification !== null);
  const quarantineCount = classified.filter(
    (m) => m.latest_action?.applied_action === 'quarantine_review_spam'
  ).length;
  const archiveCount = classified.filter(
    (m) => m.latest_action?.applied_action === 'label_and_archive'
  ).length;
  const reviewCount = classified.filter(
    (m) => m.latest_action?.applied_action === 'route_needs_review'
  ).length;
  const labelKeepCount = classified.length - quarantineCount - archiveCount - reviewCount;

  const affectedSamples = classified.slice(0, 5);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/45 p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby="confirm-live-title"
    >
      <div className="w-full max-w-lg rounded-lg border border-slate-200 bg-white shadow-xl">
        <div className="flex items-start justify-between border-b border-slate-200 px-6 py-4">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-md bg-amber-50 text-amber-700 border border-amber-200">
              <AlertTriangle className="h-5 w-5" />
            </div>
            <div>
              <h2 id="confirm-live-title" className="text-base font-semibold text-slate-900">
                Confirm Live Inbox Labeling ({classified.length} messages)
              </h2>
              <p className="text-xs text-slate-500 mt-0.5">
                {source === 'live'
                  ? 'Changes will be written to your connected Gmail account.'
                  : 'Changes will be applied to the Sandbox Replay mailbox state.'}
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onCancel}
            disabled={busy}
            className="rounded-md p-1.5 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
            aria-label="Close confirmation dialog"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="space-y-4 px-6 py-5 text-sm text-slate-700">
          <p className="leading-relaxed">
            This operation is non-destructive (no emails are deleted), but it will add{' '}
            <span className="font-mono text-xs text-slate-900">Triage/*</span> labels and remove{' '}
            <span className="font-mono text-xs text-slate-900">INBOX</span> on high-confidence spam
            quarantine or low-priority promotional items.
          </p>

          <div className="grid grid-cols-2 gap-3 border-y border-slate-200 py-3 text-xs">
            <div className="flex items-center justify-between">
              <span className="text-slate-500">Label &amp; keep in Inbox</span>
              <span className="font-mono font-semibold tabular-nums text-slate-900">
                {labelKeepCount}
              </span>
            </div>
            <div className="flex items-center justify-between">
              <span className="text-slate-500">Quarantine (Review-Spam)</span>
              <span className="font-mono font-semibold tabular-nums text-rose-700">
                {quarantineCount}
              </span>
            </div>
            <div className="flex items-center justify-between">
              <span className="text-slate-500">Needs-Review (&lt;0.85)</span>
              <span className="font-mono font-semibold tabular-nums text-amber-700">
                {reviewCount}
              </span>
            </div>
            <div className="flex items-center justify-between">
              <span className="text-slate-500">Label &amp; archive promo</span>
              <span className="font-mono font-semibold tabular-nums text-slate-900">
                {archiveCount}
              </span>
            </div>
          </div>

          {affectedSamples.length > 0 && (
            <div>
              <p className="text-xs font-medium text-slate-500 mb-2">
                Sample messages to update ({affectedSamples.length} of {classified.length}):
              </p>
              <ul className="divide-y divide-slate-100 border border-slate-200 rounded-md">
                {affectedSamples.map((m) => (
                  <li key={m.message_id} className="flex items-center justify-between gap-3 px-3 py-2 text-xs">
                    <span className="truncate font-medium text-slate-800">{m.subject}</span>
                    <span className="shrink-0 font-mono text-slate-500">
                      {m.latest_action?.labels_added.join(', ') || 'Pending plan'}
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>

        <div className="flex items-center justify-end gap-3 border-t border-slate-200 bg-slate-50 px-6 py-3.5 rounded-b-lg">
          <button
            type="button"
            onClick={onCancel}
            disabled={busy}
            className="rounded-md border border-slate-300 bg-white px-4 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50 whitespace-nowrap"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={onConfirm}
            disabled={busy || classified.length === 0}
            className="rounded-md bg-slate-900 px-4 py-2 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50 whitespace-nowrap"
          >
            {busy ? 'Applying Labels...' : `Apply to ${classified.length} Messages`}
          </button>
        </div>
      </div>
    </div>
  );
}
