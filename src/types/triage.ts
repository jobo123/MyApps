export type EmailType =
  | 'Actionable'
  | 'Alerts/Logs'
  | 'Recruiter/Career'
  | 'Receipts/Finance'
  | 'Newsletter/Promo'
  | 'Other';

export type PriorityTier = 'P1_Urgent' | 'P2_Normal' | 'P3_Low';

export interface TriageClassification {
  source: 'rule' | 'llm';
  rule_name: string | null;
  email_type: EmailType;
  priority: PriorityTier;
  is_spam_candidate: boolean;
  confidence: number;
  rationale: string;
  prompt_version: string;
  rule_version: string;
  model_version: string;
}

export interface TriageActionSummary {
  mode: 'dry_run' | 'live';
  applied_action: string;
  labels_added: string[];
  labels_removed: string[];
  executed: boolean;
}

export interface TriageFeedbackSummary {
  inferred_override_type: string;
  override_detected: boolean;
  notes: string;
}

export interface TriagedMessage {
  message_id: string;
  thread_id: string;
  account_id: string;
  received_at: string | null;
  sender: string;
  sender_email: string;
  sender_domain: string;
  subject: string;
  snippet: string;
  cleaned_body: string;
  raw_headers: Record<string, string>;
  gmail_label_ids: string[];
  pii_redactions_count: number;
  pii_types: string[];
  classification: TriageClassification | null;
  latest_action: TriageActionSummary | null;
  feedback: TriageFeedbackSummary | null;
}

export interface ActionLogEntry {
  action_id: string;
  message_id: string;
  thread_id: string;
  mode: 'dry_run' | 'live';
  prompt_version: string;
  rule_version: string;
  model_version: string;
  confidence: number;
  applied_action: string;
  labels_added: string[];
  labels_removed: string[];
  executed: boolean;
  created_at: string | null;
}

export interface SyncStateEntry {
  account_id: string;
  history_id: string | null;
  last_sync_at: string | null;
  sync_mode: string;
  messages_synced: number;
}

export interface FeedbackLogEntry {
  feedback_id: string;
  message_id: string;
  thread_id: string;
  predicted_email_type: EmailType;
  predicted_priority: PriorityTier;
  predicted_spam: boolean;
  predicted_labels: string[];
  observed_gmail_labels: string[];
  inferred_override_type: string;
  override_detected: boolean;
  notes: string;
  evaluated_at: string | null;
}

export interface TriageStatusResponse {
  command: string;
  config: {
    prompt_version: string;
    rule_version: string;
    model_version: string;
    confidence_threshold: number;
    spam_confidence_threshold: number;
    archive_low_priority_promos: boolean;
    inbox_query: string;
  };
  messages: TriagedMessage[];
  action_logs: ActionLogEntry[];
  sync_states: SyncStateEntry[];
  feedback_logs: FeedbackLogEntry[];
}
