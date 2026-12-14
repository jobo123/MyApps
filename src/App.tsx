import { useCallback, useEffect, useMemo, useState } from 'react';
import type { User } from 'firebase/auth';
import {
  Activity,
  AlertCircle,
  CheckCircle2,
  Database,
  Eye,
  Filter,
  GitCompare,
  Inbox,
  Layers,
  LogOut,
  Play,
  RefreshCw,
  RotateCcw,
  Search,
  ShieldAlert,
  ShieldCheck,
} from 'lucide-react';
import { ConfirmLiveModal } from './components/ConfirmLiveModal';
import { GoogleSignInButton } from './components/GoogleSignInButton';
import { MessageDrawer } from './components/MessageDrawer';
import {
  fetchTriageStatus,
  resetAccountState,
  runAct,
  runClassify,
  runEvaluate,
  runIngest,
  submitManualOverride,
} from './lib/api';
import { getAccessToken, googleSignIn, initAuth, logout } from './lib/firebaseAuth';
import type { TriagedMessage, TriageStatusResponse } from './types/triage';

type NavTab = 'rollout' | 'queue' | 'audit' | 'feedback' | 'ledger';

const DETERMINISTIC_RULES_SPEC = [
  {
    name: 'blocklist_spam_bait',
    trigger: 'Blocked sender/domain or deterministic spam-bait patterns',
    route: 'Newsletter/Promo · P3_Low · Spam Candidate (0.96)',
  },
  {
    name: 'vip_sender_allowlist',
    trigger: 'VIP executive/security sender or allowlisted domain',
    route: 'Actionable · P1_Urgent · Keep Inbox (0.95)',
  },
  {
    name: 'monitoring_security_alert',
    trigger: 'PagerDuty, Datadog, Sentry, GitHub Alerts, Google Security (non-promo)',
    route: 'Alerts/Logs · P1_Urgent / P2_Normal (0.94)',
  },
  {
    name: 'verified_billing_receipt',
    trigger: 'Verified Stripe, AWS Billing, Uber, Apple receipts or payment failures',
    route: 'Receipts/Finance · P2_Normal (failed) / P3_Low (0.93)',
  },
  {
    name: 'bulk_list_unsubscribe_newsletter',
    trigger: 'List-Unsubscribe + Precedence: bulk/list without security/career signals',
    route: 'Newsletter/Promo · P3_Low (0.92)',
  },
];

export default function App() {
  const [activeTab, setActiveTab] = useState<NavTab>('rollout');
  const [source, setSource] = useState<'sandbox' | 'live'>('sandbox');
  const [inboxQuery, setInboxQuery] = useState('in:inbox');
  const [fullBackfill, setFullBackfill] = useState(true);
  const [maxMessages, setMaxMessages] = useState(100);

  const [user, setUser] = useState<User | null>(null);
  const [hasToken, setHasToken] = useState(false);
  const [isLoggingIn, setIsLoggingIn] = useState(false);

  const [statusData, setStatusData] = useState<TriageStatusResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [noticeMsg, setNoticeMsg] = useState<string | null>(null);

  const [searchTerm, setSearchTerm] = useState('');
  const [typeFilter, setTypeFilter] = useState<string>('all');
  const [priorityFilter, setPriorityFilter] = useState<string>('all');
  const [selectedMessage, setSelectedMessage] = useState<TriagedMessage | null>(null);
  const [confirmLiveOpen, setConfirmLiveOpen] = useState(false);

  const loadStatus = useCallback(async () => {
    try {
      const data = await fetchTriageStatus();
      setStatusData(data);
      setSelectedMessage((prev) =>
        prev ? data.messages.find((m) => m.message_id === prev.message_id) || null : null
      );
    } catch (err) {
      setErrorMsg((err as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadStatus();
    const unsub = initAuth(
      (authUser) => {
        setUser(authUser);
        setHasToken(Boolean(getAccessToken()));
      },
      () => {
        setHasToken(Boolean(getAccessToken()));
      }
    );
    return () => unsub();
  }, [loadStatus]);

  const handleGoogleSignIn = async () => {
    setIsLoggingIn(true);
    setErrorMsg(null);
    try {
      const res = await googleSignIn();
      if (res) {
        setUser(res.user);
        setHasToken(true);
        setSource('live');
        setNoticeMsg(`Connected Gmail for ${res.user.email || 'signed-in account'}.`);
      }
    } catch (err) {
      setErrorMsg((err as Error).message);
    } finally {
      setIsLoggingIn(false);
    }
  };

  const handleLogout = async () => {
    await logout();
    setUser(null);
    setHasToken(false);
    setSource('sandbox');
    setNoticeMsg('Signed out of Gmail session.');
  };

  const executeStage = async (
    label: string,
    fn: () => Promise<Record<string, unknown>>,
    successSummary: (res: Record<string, unknown>) => string
  ) => {
    setBusyAction(label);
    setErrorMsg(null);
    setNoticeMsg(null);
    try {
      const result = await fn();
      await loadStatus();
      setNoticeMsg(successSummary(result));
    } catch (err) {
      setErrorMsg((err as Error).message);
    } finally {
      setBusyAction(null);
    }
  };

  const accountMessages = useMemo(() => {
    const all = statusData?.messages || [];
    if (source === 'sandbox') {
      return all.filter((m) => m.account_id === 'sandbox-inbox@acme-corp.example');
    }
    return all.filter((m) => m.account_id !== 'sandbox-inbox@acme-corp.example');
  }, [statusData, source]);

  const metrics = useMemo(() => {
    const total = accountMessages.length;
    const classified = accountMessages.filter((m) => m.classification !== null);
    const ruleHits = classified.filter((m) => m.classification?.source === 'rule').length;
    const llmHits = classified.filter((m) => m.classification?.source === 'llm').length;
    const p1Count = classified.filter((m) => m.classification?.priority === 'P1_Urgent').length;
    const spamCount = classified.filter((m) => m.classification?.is_spam_candidate).length;
    const reviewCount = classified.filter(
      (m) => (m.classification?.confidence ?? 1) < (statusData?.config.confidence_threshold ?? 0.85)
    ).length;
    const piiCount = accountMessages.reduce((acc, m) => acc + m.pii_redactions_count, 0);
    const liveApplied = accountMessages.filter((m) => m.latest_action?.executed).length;
    const overrides = accountMessages.filter((m) => m.feedback?.override_detected).length;
    const evaluated = accountMessages.filter((m) => m.feedback !== null).length;
    const agreement = evaluated > 0 ? Math.round(((evaluated - overrides) / evaluated) * 100) : null;

    return {
      total,
      classified: classified.length,
      ruleHits,
      llmHits,
      p1Count,
      spamCount,
      reviewCount,
      piiCount,
      liveApplied,
      overrides,
      evaluated,
      agreement,
    };
  }, [accountMessages, statusData]);

  const filteredMessages = useMemo(() => {
    return accountMessages.filter((m) => {
      if (typeFilter !== 'all' && m.classification?.email_type !== typeFilter) {
        return false;
      }
      if (priorityFilter !== 'all' && m.classification?.priority !== priorityFilter) {
        return false;
      }
      if (searchTerm.trim()) {
        const q = searchTerm.toLowerCase();
        return (
          m.subject.toLowerCase().includes(q) ||
          m.sender.toLowerCase().includes(q) ||
          m.cleaned_body.toLowerCase().includes(q)
        );
      }
      return true;
    });
  }, [accountMessages, typeFilter, priorityFilter, searchTerm]);

  const activeSyncState = useMemo(() => {
    const list = statusData?.sync_states || [];
    if (source === 'sandbox') {
      return list.find((s) => s.account_id === 'sandbox-inbox@acme-corp.example') || null;
    }
    return list.find((s) => s.account_id !== 'sandbox-inbox@acme-corp.example') || null;
  }, [statusData, source]);

  const tabTitles: Record<NavTab, string> = {
    rollout: 'Staged Rollout',
    queue: 'Message Queue',
    audit: 'Shadow Audit & Rules',
    feedback: 'Feedback Loop',
    ledger: 'Action Ledger',
  };

  return (
    <div className="min-h-screen flex bg-slate-50 text-slate-900">
      {/* Left Sidebar (256px) */}
      <aside className="w-64 shrink-0 border-r border-slate-200 bg-white flex flex-col">
        <div className="h-14 flex items-center px-5 border-b border-slate-200">
          <span className="text-base font-bold tracking-tight text-slate-900 whitespace-nowrap">
            Inbox Triage
          </span>
        </div>

        <nav className="flex-1 px-3 py-4 space-y-1" aria-label="Workspace sections">
          {(
            [
              { id: 'rollout', label: 'Staged Rollout', icon: Layers },
              { id: 'queue', label: 'Message Queue', icon: Inbox },
              { id: 'audit', label: 'Shadow Audit & Rules', icon: ShieldAlert },
              { id: 'feedback', label: 'Feedback Loop', icon: GitCompare },
              { id: 'ledger', label: 'Action Ledger', icon: Database },
            ] as const
          ).map(({ id, label, icon: Icon }) => {
            const active = activeTab === id;
            return (
              <button
                key={id}
                type="button"
                onClick={() => setActiveTab(id)}
                className={`w-full flex items-center gap-3 px-3 py-2 rounded-md text-sm font-medium transition-colors whitespace-nowrap ${
                  active
                    ? 'bg-slate-900 text-white'
                    : 'text-slate-600 hover:bg-slate-100 hover:text-slate-900'
                }`}
              >
                <Icon className="h-4 w-4 shrink-0" />
                <span className="truncate">{label}</span>
              </button>
            );
          })}
        </nav>

        <div className="border-t border-slate-200 p-4 space-y-2 text-xs text-slate-600">
          <div className="flex items-center justify-between">
            <span className="text-slate-500">Model</span>
            <span className="font-mono text-slate-900">
              {statusData?.config.model_version || 'gemini-4-hydrogen'}
            </span>
          </div>
          <div className="flex items-center justify-between">
            <span className="text-slate-500">Confidence Gate</span>
            <span className="font-mono tabular-nums text-slate-900">
              &ge; {(statusData?.config.confidence_threshold ?? 0.85).toFixed(2)}
            </span>
          </div>
          <div className="flex items-center justify-between">
            <span className="text-slate-500">Prompt / Rules</span>
            <span className="font-mono text-slate-900">
              {statusData?.config.prompt_version || 'v1.2.0'} / {statusData?.config.rule_version || 'v1.1.0'}
            </span>
          </div>
        </div>
      </aside>

      {/* Main Content */}
      <div className="flex-1 min-w-0 flex flex-col">
        {/* Top Bar Contract */}
        <header className="h-14 border-b border-slate-200 bg-white px-6 flex items-center justify-between gap-8">
          <div className="flex items-center gap-2 text-sm min-w-0">
            <span className="text-slate-500 whitespace-nowrap">Gmail Pipeline</span>
            <span className="text-slate-300" aria-hidden="true">/</span>
            <h1 className="font-semibold text-slate-900 truncate whitespace-nowrap">
              {tabTitles[activeTab]}
            </h1>
          </div>

          <div className="flex items-center gap-3 shrink-0">
            {hasToken && user ? (
              <div className="flex items-center gap-3">
                <span className="text-xs text-slate-600 whitespace-nowrap">
                  {user.email}
                </span>
                <button
                  type="button"
                  onClick={handleLogout}
                  className="inline-flex items-center gap-1.5 rounded-md border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 whitespace-nowrap shrink-0"
                >
                  <LogOut className="h-3.5 w-3.5" />
                  <span>Disconnect</span>
                </button>
              </div>
            ) : (
              <GoogleSignInButton
                onClick={handleGoogleSignIn}
                disabled={isLoggingIn}
                label={isLoggingIn ? 'Connecting...' : 'Sign in with Google'}
              />
            )}
          </div>
        </header>

        {/* Workspace Toolbar */}
        <div className="border-b border-slate-200 bg-white px-6 py-3 flex flex-wrap items-center justify-between gap-4">
          <div className="flex items-center gap-4">
            <div className="inline-flex items-center p-1 bg-slate-100 rounded-md border border-slate-200">
              <button
                type="button"
                onClick={() => setSource('sandbox')}
                className={`px-3 py-1 text-xs font-medium rounded transition-colors whitespace-nowrap ${
                  source === 'sandbox'
                    ? 'bg-white text-slate-900 shadow-sm'
                    : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                Sandbox Replay
              </button>
              <button
                type="button"
                onClick={() => setSource('live')}
                className={`px-3 py-1 text-xs font-medium rounded transition-colors whitespace-nowrap ${
                  source === 'live'
                    ? 'bg-white text-slate-900 shadow-sm'
                    : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                Live Gmail
              </button>
            </div>

            {source === 'live' && !hasToken && (
              <span className="text-xs text-amber-700">
                Sign in with Google above to sync your live Gmail inbox.
              </span>
            )}
            {activeSyncState && (
              <div className="hidden lg:flex items-center gap-2 text-xs text-slate-500">
                <span>Cursor:</span>
                <span className="font-mono text-slate-800">
                  {activeSyncState.history_id || 'initial'}
                </span>
                <span aria-hidden="true">·</span>
                <span>{activeSyncState.sync_mode}</span>
              </div>
            )}
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={loadStatus}
              disabled={busyAction !== null}
              className="inline-flex items-center gap-1.5 rounded-md border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 whitespace-nowrap"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              <span>Refresh</span>
            </button>
            {source === 'sandbox' && (
              <button
                type="button"
                disabled={busyAction !== null}
                onClick={() =>
                  executeStage(
                    'reset',
                    () => resetAccountState('sandbox-inbox@acme-corp.example'),
                    (r) => `Cleared ${r.deleted_messages ?? 0} sandbox messages from DuckDB.`
                  )
                }
                className="inline-flex items-center gap-1.5 rounded-md border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 whitespace-nowrap"
              >
                <RotateCcw className="h-3.5 w-3.5" />
                <span>Reset Sandbox</span>
              </button>
            )}
          </div>
        </div>

        {/* Alerts */}
        {errorMsg && (
          <div className="mx-6 mt-4 flex items-start justify-between gap-3 rounded-md border border-rose-200 bg-rose-50 px-4 py-3 text-xs text-rose-800">
            <div className="flex items-center gap-2">
              <AlertCircle className="h-4 w-4 shrink-0" />
              <span>{errorMsg}</span>
            </div>
            <button
              type="button"
              onClick={() => setErrorMsg(null)}
              className="font-medium underline shrink-0"
            >
              Dismiss
            </button>
          </div>
        )}
        {noticeMsg && (
          <div className="mx-6 mt-4 flex items-start justify-between gap-3 rounded-md border border-emerald-200 bg-emerald-50 px-4 py-3 text-xs text-emerald-800">
            <div className="flex items-center gap-2">
              <CheckCircle2 className="h-4 w-4 shrink-0" />
              <span>{noticeMsg}</span>
            </div>
            <button
              type="button"
              onClick={() => setNoticeMsg(null)}
              className="font-medium underline shrink-0"
            >
              Dismiss
            </button>
          </div>
        )}

        {/* Viewport Body */}
        <main className="flex-1 p-6 max-w-[1360px] w-full space-y-6">
          {/* Top KPI Strip */}
          <div className="grid grid-cols-2 md:grid-cols-5 border border-slate-200 bg-white rounded-md divide-y md:divide-y-0 md:divide-x divide-slate-200">
            <div className="px-4 py-3.5">
              <div className="text-xs text-slate-500">Ingested Messages</div>
              <div className="mt-1 text-xl font-semibold font-mono tabular-nums text-slate-900">
                {metrics.total}
              </div>
              <div className="mt-0.5 text-xs text-slate-500 tabular-nums">
                {metrics.piiCount} PII redactions
              </div>
            </div>
            <div className="px-4 py-3.5">
              <div className="text-xs text-slate-500">Classified</div>
              <div className="mt-1 text-xl font-semibold font-mono tabular-nums text-slate-900">
                {metrics.classified}
              </div>
              <div className="mt-0.5 text-xs text-slate-500 tabular-nums">
                {metrics.ruleHits} rule · {metrics.llmHits} Gemini
              </div>
            </div>
            <div className="px-4 py-3.5">
              <div className="text-xs text-slate-500">P1 Urgent</div>
              <div className="mt-1 text-xl font-semibold font-mono tabular-nums text-amber-700">
                {metrics.p1Count}
              </div>
              <div className="mt-0.5 text-xs text-slate-500">Retained in Inbox</div>
            </div>
            <div className="px-4 py-3.5">
              <div className="text-xs text-slate-500">Spam / Needs Review</div>
              <div className="mt-1 text-xl font-semibold font-mono tabular-nums text-rose-700">
                {metrics.spamCount} / {metrics.reviewCount}
              </div>
              <div className="mt-0.5 text-xs text-slate-500">Zero auto-deletes</div>
            </div>
            <div className="px-4 py-3.5">
              <div className="text-xs text-slate-500">Override Agreement</div>
              <div className="mt-1 text-xl font-semibold font-mono tabular-nums text-emerald-700">
                {metrics.agreement !== null ? `${metrics.agreement}%` : '—'}
              </div>
              <div className="mt-0.5 text-xs text-slate-500 tabular-nums">
                {metrics.overrides} override(s) in {metrics.evaluated}
              </div>
            </div>
          </div>

          {loading ? (
            <div className="border border-slate-200 bg-white rounded-md p-8 text-sm text-slate-500">
              Loading DuckDB triage state...
            </div>
          ) : (
            <>
              {/* TAB 1: Staged Rollout */}
              {activeTab === 'rollout' && (
                <div className="space-y-6">
                  <div className="grid grid-cols-1 lg:grid-cols-4 gap-4">
                    {/* Stage 1 */}
                    <section className="border border-slate-200 bg-white rounded-md p-5 flex flex-col justify-between space-y-4">
                      <div className="space-y-2">
                        <div className="text-xs font-mono text-slate-500">01. Ingest &amp; Scrub</div>
                        <h2 className="text-sm font-semibold text-slate-900">
                          Incremental Gmail Sync
                        </h2>
                        <p className="text-xs text-slate-600 leading-relaxed">
                          Syncs via <span className="font-mono">users.history.list</span> with{' '}
                          <span className="font-mono">messages.list</span> fallback, strips quoted
                          replies, and scrubs OTPs, tokens, and phone numbers before DuckDB storage.
                        </p>
                        <div className="pt-2 space-y-2.5">
                          <div>
                            <span className="block text-xs text-slate-600 mb-1">
                              Scope preset
                            </span>
                            <div className="grid grid-cols-2 gap-1.5">
                              {[
                                { label: 'Existing Inbox', q: 'in:inbox', full: true },
                                { label: 'Unread Only', q: 'in:inbox is:unread', full: false },
                                { label: 'Last 30 Days', q: 'newer_than:30d', full: true },
                                { label: 'Archived / All', q: '-in:spam -in:trash', full: true },
                              ].map((preset) => (
                                <button
                                  key={preset.label}
                                  type="button"
                                  onClick={() => {
                                    setInboxQuery(preset.q);
                                    setFullBackfill(preset.full);
                                  }}
                                  className={`rounded border px-2 py-1 text-left text-[11px] font-medium transition-colors whitespace-nowrap truncate ${
                                    inboxQuery === preset.q
                                      ? 'border-slate-900 bg-slate-900 text-white'
                                      : 'border-slate-200 bg-slate-50 text-slate-700 hover:bg-slate-100'
                                  }`}
                                >
                                  {preset.label}
                                </button>
                              ))}
                            </div>
                          </div>
                          <label className="block text-xs text-slate-600">
                            Gmail query
                            <input
                              type="text"
                              value={inboxQuery}
                              onChange={(e) => setInboxQuery(e.target.value)}
                              className="mt-1 w-full rounded-md border border-slate-200 px-2.5 py-1.5 text-xs font-mono text-slate-900"
                            />
                          </label>
                          <div className="flex items-center justify-between gap-2">
                            <label className="block text-xs text-slate-600 flex-1">
                              Batch limit
                              <input
                                type="number"
                                min={1}
                                max={250}
                                value={maxMessages}
                                onChange={(e) => setMaxMessages(Number(e.target.value || 100))}
                                className="mt-1 w-full rounded-md border border-slate-200 px-2.5 py-1.5 text-xs font-mono tabular-nums text-slate-900"
                              />
                            </label>
                            <label className="flex items-center gap-1.5 text-xs text-slate-700 pt-4 cursor-pointer select-none">
                              <input
                                type="checkbox"
                                checked={fullBackfill}
                                onChange={(e) => setFullBackfill(e.target.checked)}
                                className="rounded border-slate-300 text-slate-900"
                              />
                              <span>Full backfill</span>
                            </label>
                          </div>
                        </div>
                      </div>
                      <button
                        type="button"
                        disabled={busyAction !== null || (source === 'live' && !hasToken)}
                        onClick={() =>
                          executeStage(
                            'ingest',
                            () =>
                              runIngest({
                                source,
                                query: inboxQuery,
                                maxMessages,
                                full: fullBackfill,
                              }),
                            (r) =>
                              `Ingested ${r.messages_ingested} messages (${r.sync_mode}); PII scrubbed in ${r.messages_with_pii_scrubbed}.`
                          )
                        }
                        className="w-full inline-flex items-center justify-center gap-2 rounded-md bg-slate-900 px-4 py-2 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50 whitespace-nowrap"
                      >
                        <Play className="h-3.5 w-3.5" />
                        <span>{busyAction === 'ingest' ? 'Syncing...' : 'Run Stage 1: Ingest'}</span>
                      </button>
                    </section>

                    {/* Stage 2 */}
                    <section className="border border-slate-200 bg-white rounded-md p-5 flex flex-col justify-between space-y-4">
                      <div className="space-y-2">
                        <div className="text-xs font-mono text-slate-500">02. Rules &amp; Classify</div>
                        <h2 className="text-sm font-semibold text-slate-900">
                          Rules First, Gemini Fallback
                        </h2>
                        <p className="text-xs text-slate-600 leading-relaxed">
                          Evaluates allowlists, blocklists, monitoring alerts, and bulk headers
                          deterministically. Ambiguous threads invoke structured Gemini classification
                          with few-shot edge-case calibration.
                        </p>
                      </div>
                      <div className="space-y-2">
                        <button
                          type="button"
                          disabled={busyAction !== null || metrics.total === 0}
                          onClick={() =>
                            executeStage(
                              'classify',
                              () => runClassify({ limit: 200, force: false }),
                              (r) =>
                                `Classified ${r.processed} messages (${r.rule_classified} deterministic rules, ${r.llm_classified} Gemini).`
                            )
                          }
                          className="w-full inline-flex items-center justify-center gap-2 rounded-md bg-slate-900 px-4 py-2 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50 whitespace-nowrap"
                        >
                          <Activity className="h-3.5 w-3.5" />
                          <span>
                            {busyAction === 'classify' ? 'Classifying...' : 'Run Stage 2: Classify'}
                          </span>
                        </button>
                        <button
                          type="button"
                          disabled={busyAction !== null || metrics.total === 0}
                          onClick={() =>
                            executeStage(
                              'classify-force',
                              () => runClassify({ limit: 200, force: true }),
                              (r) =>
                                `Re-classified ${r.processed} messages (${r.rule_classified} rules, ${r.llm_classified} Gemini).`
                            )
                          }
                          className="w-full rounded-md border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50 whitespace-nowrap"
                        >
                          Re-run All Classifications
                        </button>
                      </div>
                    </section>

                    {/* Stage 3 */}
                    <section className="border border-slate-200 bg-white rounded-md p-5 flex flex-col justify-between space-y-4">
                      <div className="space-y-2">
                        <div className="text-xs font-mono text-slate-500">03. Shadow Dry-Run</div>
                        <h2 className="text-sm font-semibold text-slate-900">
                          Plan Actions Without Mutation
                        </h2>
                        <p className="text-xs text-slate-600 leading-relaxed">
                          Simulates label assignments, <span className="font-mono">Triage/Review-Spam</span>{' '}
                          quarantine, and <span className="font-mono">Triage/Needs-Review</span> routing
                          for confidence &lt; 0.85 without touching Gmail.
                        </p>
                      </div>
                      <div className="space-y-2">
                        <button
                          type="button"
                          disabled={busyAction !== null || metrics.classified === 0}
                          onClick={() =>
                            executeStage(
                              'dry-run',
                              () => runAct({ mode: 'dry_run', source }),
                              (r) => {
                                const counts = (r.counts || {}) as Record<string, number>;
                                return `Dry-run planned ${counts.simulated_dry_run ?? 0} non-destructive actions.`;
                              }
                            )
                          }
                          className="w-full inline-flex items-center justify-center gap-2 rounded-md bg-slate-900 px-4 py-2 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50 whitespace-nowrap"
                        >
                          <Eye className="h-3.5 w-3.5" />
                          <span>
                            {busyAction === 'dry-run' ? 'Simulating...' : 'Run Stage 3: Dry-Run'}
                          </span>
                        </button>
                        <button
                          type="button"
                          onClick={() => setActiveTab('audit')}
                          className="w-full rounded-md border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 whitespace-nowrap"
                        >
                          Inspect P1 &amp; Spam Audit
                        </button>
                      </div>
                    </section>

                    {/* Stage 4 */}
                    <section className="border border-slate-200 bg-white rounded-md p-5 flex flex-col justify-between space-y-4">
                      <div className="space-y-2">
                        <div className="text-xs font-mono text-slate-500">04. Live &amp; Feedback</div>
                        <h2 className="text-sm font-semibold text-slate-900">
                          Idempotent Apply &amp; Eval
                        </h2>
                        <p className="text-xs text-slate-600 leading-relaxed">
                          Applies verified <span className="font-mono">Triage/*</span> labels safely
                          (never deletes), skips already-applied versions, and compares predictions
                          against later user label edits.
                        </p>
                      </div>
                      <div className="space-y-2">
                        <button
                          type="button"
                          disabled={
                            busyAction !== null ||
                            metrics.classified === 0 ||
                            (source === 'live' && !hasToken)
                          }
                          onClick={() => setConfirmLiveOpen(true)}
                          className="w-full inline-flex items-center justify-center gap-2 rounded-md bg-emerald-700 px-4 py-2 text-xs font-medium text-white hover:bg-emerald-800 disabled:opacity-50 whitespace-nowrap"
                        >
                          <ShieldCheck className="h-3.5 w-3.5" />
                          <span>Run Stage 4: Live Apply</span>
                        </button>
                        <button
                          type="button"
                          disabled={
                            busyAction !== null ||
                            metrics.classified === 0 ||
                            (source === 'live' && !hasToken)
                          }
                          onClick={() =>
                            executeStage(
                              'evaluate',
                              () => runEvaluate({ source }),
                              (r) => {
                                const fb = (r.feedback_summary || {}) as Record<string, unknown>;
                                return `Evaluated ${fb.evaluated_count ?? 0} messages; ${fb.overrides_detected ?? 0} overrides detected.`;
                              }
                            )
                          }
                          className="w-full rounded-md border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50 whitespace-nowrap"
                        >
                          {busyAction === 'evaluate' ? 'Evaluating...' : 'Evaluate Overrides'}
                        </button>
                      </div>
                    </section>
                  </div>

                  {/* Quick preview of latest triaged messages */}
                  <section className="border border-slate-200 bg-white rounded-md">
                    <div className="flex items-center justify-between border-b border-slate-200 px-5 py-3.5">
                      <div>
                        <h2 className="text-sm font-semibold text-slate-900">
                          Recent Triage Decisions
                        </h2>
                        <p className="text-xs text-slate-500">
                          Click any message row to inspect the PII-scrubbed text, rationale, and manual override controls.
                        </p>
                      </div>
                      <button
                        type="button"
                        onClick={() => setActiveTab('queue')}
                        className="text-xs font-medium text-slate-700 hover:text-slate-900 underline whitespace-nowrap"
                      >
                        View Full Queue
                      </button>
                    </div>
                    <MessageTable
                      messages={accountMessages.slice(0, 8)}
                      onSelect={setSelectedMessage}
                      emptyAction={() =>
                        executeStage(
                          'ingest',
                          () =>
                            runIngest({
                              source,
                              query: inboxQuery,
                              maxMessages,
                              full: fullBackfill,
                            }),
                          (r) => `Ingested ${r.messages_ingested} messages.`
                        )
                      }
                      source={source}
                      canIngest={source === 'sandbox' || hasToken}
                    />
                  </section>
                </div>
              )}

              {/* TAB 2: Message Queue */}
              {activeTab === 'queue' && (
                <section className="border border-slate-200 bg-white rounded-md">
                  <div className="border-b border-slate-200 px-5 py-4 flex flex-wrap items-center justify-between gap-4">
                    <div className="relative flex-1 min-w-[240px] max-w-sm">
                      <Search className="h-3.5 w-3.5 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
                      <input
                        type="text"
                        value={searchTerm}
                        onChange={(e) => setSearchTerm(e.target.value)}
                        placeholder="Search sender, subject, or sanitized body..."
                        className="w-full rounded-md border border-slate-200 pl-8 pr-3 py-1.5 text-xs text-slate-900 placeholder:text-slate-400"
                      />
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      <Filter className="h-3.5 w-3.5 text-slate-400" />
                      <select
                        value={typeFilter}
                        onChange={(e) => setTypeFilter(e.target.value)}
                        className="rounded-md border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-slate-700"
                        aria-label="Filter by email type"
                      >
                        <option value="all">All Types</option>
                        <option value="Actionable">Actionable</option>
                        <option value="Alerts/Logs">Alerts/Logs</option>
                        <option value="Recruiter/Career">Recruiter/Career</option>
                        <option value="Receipts/Finance">Receipts/Finance</option>
                        <option value="Newsletter/Promo">Newsletter/Promo</option>
                        <option value="Other">Other</option>
                      </select>
                      <select
                        value={priorityFilter}
                        onChange={(e) => setPriorityFilter(e.target.value)}
                        className="rounded-md border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-slate-700"
                        aria-label="Filter by priority tier"
                      >
                        <option value="all">All Priorities</option>
                        <option value="P1_Urgent">P1_Urgent</option>
                        <option value="P2_Normal">P2_Normal</option>
                        <option value="P3_Low">P3_Low</option>
                      </select>
                    </div>
                  </div>
                  <MessageTable
                    messages={filteredMessages}
                    onSelect={setSelectedMessage}
                    emptyAction={() =>
                      executeStage(
                        'ingest',
                        () =>
                          runIngest({
                            source,
                            query: inboxQuery,
                            maxMessages,
                            full: fullBackfill,
                          }),
                        (r) => `Ingested ${r.messages_ingested} messages.`
                      )
                    }
                    source={source}
                    canIngest={source === 'sandbox' || hasToken}
                  />
                </section>
              )}

              {/* TAB 3: Shadow Audit & Rules */}
              {activeTab === 'audit' && (
                <div className="space-y-6">
                  <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
                    <section className="border border-slate-200 bg-white rounded-md">
                      <div className="border-b border-slate-200 px-5 py-3.5">
                        <h2 className="text-sm font-semibold text-slate-900">
                          P1_Urgent Candidates ({metrics.p1Count})
                        </h2>
                        <p className="text-xs text-slate-500">
                          Audit urgent flags for false positives before enabling live rollout.
                        </p>
                      </div>
                      <div className="divide-y divide-slate-100">
                        {accountMessages
                          .filter((m) => m.classification?.priority === 'P1_Urgent')
                          .map((m) => (
                            <button
                              key={m.message_id}
                              type="button"
                              onClick={() => setSelectedMessage(m)}
                              className="w-full text-left px-5 py-3 hover:bg-slate-50 flex items-start justify-between gap-4"
                            >
                              <div className="min-w-0">
                                <div className="text-xs font-medium text-slate-900 truncate">
                                  {m.subject}
                                </div>
                                <div className="text-xs text-slate-500 mt-0.5 truncate">
                                  {m.sender_email} · {m.classification?.email_type} ·{' '}
                                  {m.classification?.rationale}
                                </div>
                              </div>
                              <span className="font-mono text-xs tabular-nums text-amber-700 shrink-0">
                                {m.classification?.confidence.toFixed(2)}
                              </span>
                            </button>
                          ))}
                        {metrics.p1Count === 0 && (
                          <div className="px-5 py-6 text-xs text-slate-500">
                            No P1_Urgent items in the current classification set.
                          </div>
                        )}
                      </div>
                    </section>

                    <section className="border border-slate-200 bg-white rounded-md">
                      <div className="border-b border-slate-200 px-5 py-3.5">
                        <h2 className="text-sm font-semibold text-slate-900">
                          Spam Quarantine Candidates ({metrics.spamCount})
                        </h2>
                        <p className="text-xs text-slate-500">
                          Routed to Triage/Review-Spam (never auto-deleted). Verify zero false positives.
                        </p>
                      </div>
                      <div className="divide-y divide-slate-100">
                        {accountMessages
                          .filter((m) => m.classification?.is_spam_candidate)
                          .map((m) => (
                            <button
                              key={m.message_id}
                              type="button"
                              onClick={() => setSelectedMessage(m)}
                              className="w-full text-left px-5 py-3 hover:bg-slate-50 flex items-start justify-between gap-4"
                            >
                              <div className="min-w-0">
                                <div className="text-xs font-medium text-slate-900 truncate">
                                  {m.subject}
                                </div>
                                <div className="text-xs text-slate-500 mt-0.5 truncate">
                                  {m.sender_email} · {m.classification?.rationale}
                                </div>
                              </div>
                              <span className="font-mono text-xs tabular-nums text-rose-700 shrink-0">
                                {m.classification?.confidence.toFixed(2)}
                              </span>
                            </button>
                          ))}
                        {metrics.spamCount === 0 && (
                          <div className="px-5 py-6 text-xs text-slate-500">
                            No spam candidates flagged in the current dataset.
                          </div>
                        )}
                      </div>
                    </section>
                  </div>

                  <section className="border border-slate-200 bg-white rounded-md">
                    <div className="border-b border-slate-200 px-5 py-3.5">
                      <h2 className="text-sm font-semibold text-slate-900">
                        Deterministic Pre-LLM Rules ({statusData?.config.rule_version || 'v1.1.0'})
                      </h2>
                      <p className="text-xs text-slate-500">
                        Evaluated in priority order before invoking Gemini. Ambiguous messages fall
                        through to structured LLM classification.
                      </p>
                    </div>
                    <div className="overflow-x-auto">
                      <table className="w-full text-left text-xs">
                        <thead className="border-b border-slate-200 bg-slate-50 text-slate-500">
                          <tr>
                            <th className="px-5 py-2.5 font-medium">Rule Identifier</th>
                            <th className="px-5 py-2.5 font-medium">Match Condition</th>
                            <th className="px-5 py-2.5 font-medium">Deterministic Decision</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-slate-100">
                          {DETERMINISTIC_RULES_SPEC.map((r) => (
                            <tr key={r.name} className="hover:bg-slate-50">
                              <td className="px-5 py-3 font-mono text-slate-900">{r.name}</td>
                              <td className="px-5 py-3 text-slate-600">{r.trigger}</td>
                              <td className="px-5 py-3 text-slate-800">{r.route}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </section>
                </div>
              )}

              {/* TAB 4: Feedback Loop */}
              {activeTab === 'feedback' && (
                <section className="border border-slate-200 bg-white rounded-md">
                  <div className="border-b border-slate-200 px-5 py-4 flex flex-wrap items-center justify-between gap-4">
                    <div>
                      <h2 className="text-sm font-semibold text-slate-900">
                        Human-Override Feedback Loop
                      </h2>
                      <p className="text-xs text-slate-500">
                        Compares predicted triage labels against current Gmail labels to surface misclassifications.
                      </p>
                    </div>
                    <button
                      type="button"
                      disabled={
                        busyAction !== null ||
                        metrics.classified === 0 ||
                        (source === 'live' && !hasToken)
                      }
                      onClick={() =>
                        executeStage(
                          'evaluate',
                          () => runEvaluate({ source }),
                          (r) => {
                            const fb = (r.feedback_summary || {}) as Record<string, unknown>;
                            return `Evaluated ${fb.evaluated_count ?? 0} messages; ${fb.overrides_detected ?? 0} override(s) logged.`;
                          }
                        )
                      }
                      className="rounded-md bg-slate-900 px-4 py-2 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50 whitespace-nowrap"
                    >
                      {busyAction === 'evaluate' ? 'Evaluating...' : 'Run Evaluation Now'}
                    </button>
                  </div>

                  <div className="overflow-x-auto">
                    <table className="w-full text-left text-xs">
                      <thead className="border-b border-slate-200 bg-slate-50 text-slate-500">
                        <tr>
                          <th className="px-5 py-2.5 font-medium">Message</th>
                          <th className="px-5 py-2.5 font-medium">Predicted</th>
                          <th className="px-5 py-2.5 font-medium">Observed Labels</th>
                          <th className="px-5 py-2.5 font-medium">Status</th>
                          <th className="px-5 py-2.5 font-medium">Notes</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100">
                        {(statusData?.feedback_logs || []).map((fb) => (
                          <tr key={fb.feedback_id} className="hover:bg-slate-50">
                            <td className="px-5 py-3 font-mono text-slate-900">{fb.message_id}</td>
                            <td className="px-5 py-3 text-slate-700">
                              {fb.predicted_email_type} · {fb.predicted_priority}
                            </td>
                            <td className="px-5 py-3 font-mono text-slate-600">
                              {fb.observed_gmail_labels.join(', ') || 'none'}
                            </td>
                            <td className="px-5 py-3 font-medium">
                              <span
                                className={
                                  fb.override_detected ? 'text-amber-700' : 'text-emerald-700'
                                }
                              >
                                {fb.inferred_override_type}
                              </span>
                            </td>
                            <td className="px-5 py-3 text-slate-600">{fb.notes}</td>
                          </tr>
                        ))}
                        {(statusData?.feedback_logs || []).length === 0 && (
                          <tr>
                            <td colSpan={5} className="px-5 py-8 text-center text-slate-500">
                              No feedback evaluation records yet. Run Stage 4 evaluation or override a message label in the inspector.
                            </td>
                          </tr>
                        )}
                      </tbody>
                    </table>
                  </div>
                </section>
              )}

              {/* TAB 5: Action Ledger */}
              {activeTab === 'ledger' && (
                <section className="border border-slate-200 bg-white rounded-md">
                  <div className="border-b border-slate-200 px-5 py-4">
                    <h2 className="text-sm font-semibold text-slate-900">
                      DuckDB Idempotent Action Audit Log
                    </h2>
                    <p className="text-xs text-slate-500">
                      Every dry-run and live run logs message_id, thread_id, prompt_version, model_version, confidence, and applied_action.
                    </p>
                  </div>
                  <div className="overflow-x-auto">
                    <table className="w-full text-left text-xs">
                      <thead className="border-b border-slate-200 bg-slate-50 text-slate-500">
                        <tr>
                          <th className="px-4 py-2.5 font-medium">Message / Thread</th>
                          <th className="px-4 py-2.5 font-medium">Mode</th>
                          <th className="px-4 py-2.5 font-medium">Action</th>
                          <th className="px-4 py-2.5 font-medium">Labels</th>
                          <th className="px-4 py-2.5 font-medium text-right">Conf</th>
                          <th className="px-4 py-2.5 font-medium">Model / Prompt</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100">
                        {(statusData?.action_logs || []).map((log) => (
                          <tr key={log.action_id} className="hover:bg-slate-50">
                            <td className="px-4 py-2.5 font-mono text-slate-900">
                              {log.message_id} <span className="text-slate-400">· {log.thread_id}</span>
                            </td>
                            <td className="px-4 py-2.5 font-mono text-slate-700">
                              {log.mode} {log.executed ? '(executed)' : '(shadow)'}
                            </td>
                            <td className="px-4 py-2.5 font-mono text-slate-900">{log.applied_action}</td>
                            <td className="px-4 py-2.5 font-mono text-slate-600">
                              +{log.labels_added.join(', ') || 'none'}
                              {log.labels_removed.length > 0 && ` · -${log.labels_removed.join(', ')}`}
                            </td>
                            <td className="px-4 py-2.5 text-right font-mono tabular-nums text-slate-900">
                              {log.confidence.toFixed(2)}
                            </td>
                            <td className="px-4 py-2.5 font-mono text-slate-500">
                              {log.model_version} · {log.prompt_version}
                            </td>
                          </tr>
                        ))}
                        {(statusData?.action_logs || []).length === 0 && (
                          <tr>
                            <td colSpan={6} className="px-5 py-8 text-center text-slate-500">
                              No actions recorded yet. Run Stage 3 (Dry-Run) or Stage 4 (Live Apply).
                            </td>
                          </tr>
                        )}
                      </tbody>
                    </table>
                  </div>
                </section>
              )}
            </>
          )}
        </main>
      </div>

      {/* Message Inspector Drawer */}
      <MessageDrawer
        message={selectedMessage}
        onClose={() => setSelectedMessage(null)}
        busy={busyAction === 'override'}
        onApplyOverride={async (messageId, labels) => {
          await executeStage(
            'override',
            () => submitManualOverride({ messageId, labels, source }),
            () => `Saved manual override for ${messageId} and refreshed feedback log.`
          );
        }}
      />

      {/* Explicit Confirmation Dialog Before Live Gmail Mutations */}
      <ConfirmLiveModal
        isOpen={confirmLiveOpen}
        source={source}
        messages={accountMessages}
        busy={busyAction === 'live-apply'}
        onCancel={() => setConfirmLiveOpen(false)}
        onConfirm={async () => {
          await executeStage(
            'live-apply',
            () => runAct({ mode: 'live', source }),
            (r) => {
              const counts = (r.counts || {}) as Record<string, number>;
              return `Live rollout applied ${counts.executed_live ?? 0} actions (${counts.skipped_idempotent ?? 0} skipped idempotently).`;
            }
          );
          setConfirmLiveOpen(false);
        }}
      />
    </div>
  );
}

function MessageTable({
  messages,
  onSelect,
  emptyAction,
  source,
  canIngest,
}: {
  messages: TriagedMessage[];
  onSelect: (m: TriagedMessage) => void;
  emptyAction: () => void;
  source: 'sandbox' | 'live';
  canIngest: boolean;
}) {
  if (messages.length === 0) {
    return (
      <div className="px-6 py-10 text-center space-y-3">
        <p className="text-sm text-slate-600">
          No ingested messages in {source === 'sandbox' ? 'Sandbox Replay' : 'Live Gmail'} yet.
        </p>
        <button
          type="button"
          onClick={emptyAction}
          disabled={!canIngest}
          className="rounded-md bg-slate-900 px-4 py-2 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
        >
          {source === 'sandbox' ? 'Load 14 Sandbox Emails' : 'Sync Gmail Inbox'}
        </button>
      </div>
    );
  }

  return (
    <div className="overflow-x-auto">
      <table className="w-full text-left text-xs">
        <thead className="border-b border-slate-200 bg-slate-50 text-slate-500">
          <tr>
            <th className="px-5 py-2.5 font-medium">Sender &amp; Subject</th>
            <th className="px-4 py-2.5 font-medium">Classification</th>
            <th className="px-4 py-2.5 font-medium">Source</th>
            <th className="px-4 py-2.5 font-medium text-right">Conf</th>
            <th className="px-4 py-2.5 font-medium">Planned / Applied Action</th>
            <th className="px-4 py-2.5 font-medium text-right">PII</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-slate-100">
          {messages.map((m) => {
            const cls = m.classification;
            const act = m.latest_action;
            const priorityClass =
              cls?.priority === 'P1_Urgent'
                ? 'text-amber-700 font-semibold'
                : cls?.priority === 'P2_Normal'
                  ? 'text-slate-700'
                  : 'text-slate-500';

            return (
              <tr
                key={m.message_id}
                onClick={() => onSelect(m)}
                className="cursor-pointer hover:bg-slate-50 transition-colors"
              >
                <td className="px-5 py-2.5 max-w-md">
                  <div className="font-medium text-slate-900 truncate">{m.subject}</div>
                  <div className="text-slate-500 truncate mt-0.5">{m.sender}</div>
                </td>
                <td className="px-4 py-2.5 whitespace-nowrap">
                  {cls ? (
                    <div className="flex items-center gap-1.5">
                      <span className="text-slate-900 font-medium">{cls.email_type}</span>
                      <span className="text-slate-300" aria-hidden="true">·</span>
                      <span className={`font-mono ${priorityClass}`}>{cls.priority}</span>
                      {cls.is_spam_candidate && (
                        <>
                          <span className="text-slate-300" aria-hidden="true">·</span>
                          <span className="text-rose-700 font-medium">Spam</span>
                        </>
                      )}
                    </div>
                  ) : (
                    <span className="text-slate-400">Unclassified</span>
                  )}
                </td>
                <td className="px-4 py-2.5 font-mono text-slate-600 whitespace-nowrap">
                  {cls ? (cls.source === 'rule' ? `rule` : 'gemini') : '—'}
                </td>
                <td className="px-4 py-2.5 text-right font-mono tabular-nums text-slate-900 whitespace-nowrap">
                  {cls ? cls.confidence.toFixed(2) : '—'}
                </td>
                <td className="px-4 py-2.5 font-mono text-slate-700 whitespace-nowrap">
                  {act ? (
                    <span>
                      {act.applied_action}{' '}
                      <span className="text-slate-400">
                        ({act.mode === 'dry_run' ? 'dry-run' : act.executed ? 'live' : 'noop'})
                      </span>
                    </span>
                  ) : (
                    <span className="text-slate-400">Pending</span>
                  )}
                </td>
                <td className="px-4 py-2.5 text-right font-mono tabular-nums text-slate-600 whitespace-nowrap">
                  {m.pii_redactions_count > 0 ? m.pii_redactions_count : '0'}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
