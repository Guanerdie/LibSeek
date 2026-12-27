export type AuthRole = 'viewer' | 'operator' | 'admin'

export interface Principal {
  username: string
  role: AuthRole
}

export interface LoginResponse extends Principal {
  csrf_token: string
}

export interface CsrfResponse {
  csrf_token: string
}

export interface AuthSetupStatus {
  admin_initialized: boolean
  configuration_complete: boolean
}

export type PtSiteArchitecture = 'avistaz' | 'nexusphp'

export interface PtSiteArchitectureField {
  name: string
  label: string
  input_type: 'text' | 'url' | 'password'
  required: boolean
  secret: boolean
}

export interface PtSiteArchitectureOption {
  architecture: PtSiteArchitecture
  label: string
  runtime_supported: boolean
  connection_test_supported?: boolean
  fields: PtSiteArchitectureField[]
}

export interface AvistaZConfigurationSnapshot {
  architecture: 'avistaz'
  base_url: string
  username: string
  password_configured: boolean
  pid_configured: boolean
  configured: boolean
  runtime_supported: boolean
  search_ready: boolean
}

export interface NexusPhpConfigurationSnapshot {
  architecture: 'nexusphp'
  site_id: string
  display_name: string
  base_url: string
  profile_id: string | null
  cookie_configured: boolean
  passkey_configured: boolean
  configured: boolean
  runtime_supported: boolean
  search_ready: boolean
}

export type PtSiteConfigurationSnapshot =
  | AvistaZConfigurationSnapshot
  | NexusPhpConfigurationSnapshot

export interface ConfigurationSnapshot {
  nextfind: {
    base_url: string
    username: string
    password_configured: boolean
    configured: boolean
  }
  tmdb: { configured: boolean }
  outbound_proxy: {
    url: string
    username: string
    password_configured: boolean
    configured: boolean
  }
  pt_site: PtSiteConfigurationSnapshot | null
  pt_sites?: {
    avistaz: AvistaZConfigurationSnapshot | null
    nexusphp: NexusPhpConfigurationSnapshot | null
  }
  pt_site_architectures?: PtSiteArchitectureOption[]
  qbittorrent: {
    url: string
    username: string
    save_path: string
    category: string
    configured: boolean
    allow_insecure_http: boolean
  }
  configuration_complete: boolean
}

export interface ConfigurationUpdateRequest {
  nextfind?: { base_url: string; username: string; password?: string }
  tmdb?: { token?: string }
  outbound_proxy?: { url: string; username: string; password?: string }
  pt_site?:
    | {
        architecture: 'avistaz'
        base_url: string
        username: string
        pid?: string
        password?: string
      }
    | {
        architecture: 'nexusphp'
        site_id: string
        display_name: string
        base_url: string
        cookie?: string
        passkey?: string
      }
  qbittorrent?: {
    url: string
    username: string
    save_path: string
    category: string
    allow_insecure_http: boolean
    password?: string
  }
}

export type ConfigurationSection =
  | 'nextfind'
  | 'tmdb'
  | 'outbound_proxy'
  | 'pt_site'
  | 'qbittorrent'

export interface ConfigurationTestResult {
  target: ConfigurationSection
  healthy: boolean
  error_code: string | null
  message: string
}

export interface Page<T> {
  items: T[]
  page: number
  page_size: number
  total: number
}

export type DailyMediaState =
  | 'MISSING'
  | 'IDENTIFYING'
  | 'READY'
  | 'SEARCHING'
  | 'CANDIDATES'
  | 'DOWNLOADING'
  | 'COMPLETE'
  | 'NEEDS_ATTENTION'

export type DailyMediaType = 'movie' | 'tv'
export type DailyMediaRegion = '欧美' | '大陆' | '港台' | '韩国' | '日本' | '亚太'

export interface DailyMediaQuery {
  page?: number
  pageSize?: number
  state?: DailyMediaState
  mediaType?: DailyMediaType
  region?: DailyMediaRegion
  year?: number
  query?: string
}

export interface DailyMediaFilterOptions {
  media_types: DailyMediaType[]
  regions: DailyMediaRegion[]
  states: DailyMediaState[]
  years: number[]
}

export type DailySearchState = 'PENDING' | 'RUNNING' | 'SUCCEEDED' | 'FAILED'

export type DailyDownloadState =
  | 'SUBMITTING'
  | 'QUEUED'
  | 'DOWNLOADING'
  | 'PAUSED'
  | 'SEEDING'
  | 'COMPLETED'
  | 'ERROR'
  | 'OUTCOME_UNKNOWN'

export interface DailyEpisode {
  id: string
  season_number: number
  episode_number: number
  title: string | null
  air_date: string | null
  state: 'MISSING' | 'AVAILABLE' | 'DOWNLOADING'
}

export interface DailyMedia {
  id: string
  source: string
  source_item_id: string
  media_type: DailyMediaType
  tmdb_id: number | null
  title: string
  original_title: string | null
  country_codes: string[]
  original_language: string | null
  regions: DailyMediaRegion[]
  year: number | null
  poster_path: string | null
  state: DailyMediaState
  attention_reason: string | null
  discovered_at: string
  updated_at: string
}

export interface DailyMediaPage extends Page<DailyMedia> {
  filter_options: DailyMediaFilterOptions
}

export interface DailyRejectedCandidate {
  candidate_id: string | null
  title: string | null
  reasons: string[]
}

export interface DailyAutomationOutcome {
  job_id: string
  state: AutomationJobState
  created_at: string
  finished_at: string | null
  error_code: string | null
  error_message: string | null
  candidate_count: number
  selected_title: string | null
  selected_score: number | null
  search_cooldown_until: string | null
  download_skipped: string | null
  rejected: DailyRejectedCandidate[]
}

export interface DailyMediaDetail extends DailyMedia {
  episodes: DailyEpisode[]
  latest_search: DailySearch | null
  latest_automation: DailyAutomationOutcome | null
  minimum_score_override: number | null
  subscribed: boolean
  subscription_active: boolean
}

export interface DailyCandidate {
  id: string
  search_id: string
  site_id: string
  torrent_id: string
  title: string
  details_url: string | null
  size_bytes: number | null
  seeders: number | null
  resolution: string | null
  source: string | null
  codec: string | null
  download_factor: number | null
  season_coverage: number[]
  episode_coverage: string[]
  score: number
  reasons: string[]
  warnings: string[]
}

export interface DailySearch {
  id: string
  media_id: string
  site_ids: string[]
  state: DailySearchState
  error_message: string | null
  created_at: string
  finished_at: string | null
  candidates?: DailyCandidate[]
}

export type LibrarySyncState = 'IDLE' | 'RUNNING' | 'SUCCEEDED' | 'FAILED'

export interface LibrarySyncStatus {
  state: LibrarySyncState
  created: number
  updated: number
  error_message: string | null
  started_at: string | null
  finished_at: string | null
}

export interface DailyDownload {
  id: string
  media_id: string
  candidate_id: string
  info_hash: string | null
  name: string
  state: DailyDownloadState
  progress: number
  download_speed: number
  upload_speed: number
  ratio: number
  error_message: string | null
  completed_at: string | null
  seeding_seconds: number
  cleanup_state: DownloadCleanupState
  cleanup_marked_at: string | null
  cleanup_deleted_at: string | null
  created_at: string
  updated_at: string
}

export interface SelectionRules {
  minimum_score: number
  era_scores: number[]
  scarcity_discount: number
  verify_episode_ranges: boolean
}

export interface SimulationResult {
  generated_at: string
  window_days: number
  searched: number
  covered: number
  cooling: number
  with_results: number
  eligible: number
  current: number
  proposed: number
  gained: number
  lost: number
  reasons: Record<string, number>
  items: Array<{
    media_id: string
    title: string
    year: number | null
    threshold: number
    best_score: number | null
    proposed: boolean
    current: boolean
    override: boolean
  }>
}

export interface MonitoringIssues {
  last_submission: string | null
  events: Record<string, { count: number; latest: string }>
  items: Array<{
    kind: 'pending' | 'stalled' | 'error'
    media_id: string
    title: string
    since: string
    hours: number
    progress: number
    state: string
    marked: boolean
  }>
}

export interface AutomationPolicy {
  era_scores?: number[]
  scarcity_discount?: number
  verify_episode_ranges?: boolean
  enabled: boolean
  dry_run: boolean
  auto_identify: boolean
  scope_mode: 'filters' | 'selected'
  regions: DailyMediaRegion[]
  years: number[]
  selected_media_ids: string[]
  site_ids: string[]
  media_types: DailyMediaType[]
  minimum_score: number
  minimum_seeders: number
  max_size_bytes: number | null
  allow_warnings: boolean
  interval_minutes: number
  retry_delay_minutes: number
  max_attempts: number
  daily_download_limit: number
  daily_download_bytes: number | null
  cooldown_tier_1_hours: number
  cooldown_tier_2_hours: number
  cooldown_tier_3_hours: number
  variety_recent_episodes: number
  automate_variety: boolean
  weight_resolution: number
  weight_size: number
  weight_source: number
  weight_seeders: number
  weight_promotion: number
  seeder_floor: number
  cleanup_enabled: boolean
  cleanup_dry_run: boolean
  cleanup_after_days: number
  cleanup_min_seeding_days: number
  cleanup_grace_days: number
  cleanup_require_library_confirmed: boolean
  cleanup_daily_limit: number
  // Let downloads that predate space reclaim into it once they qualify.
  cleanup_release_backlog: boolean
  updated_at: string
  last_run_at: string | null
}

export type AutomationJobState = 'PENDING' | 'RUNNING' | 'RETRY_WAIT' | 'SUCCEEDED' | 'FAILED'
export type AutomationJobOutcome = 'downloaded' | 'existing_download' | 'awaiting_library' | 'no_match' | 'dry_run' | 'skipped' | 'unknown' | 'failed'
export type AutomationOutcomeCounts = Record<Exclude<AutomationJobOutcome, 'failed'>, number>

export interface AutomationJob {
  id: string
  run_id: string
  media_id: string
  media_title: string
  state: AutomationJobState
  outcome?: AutomationJobOutcome | null
  search_id: string | null
  selected_candidate_id: string | null
  download_id: string | null
  retry_of_job_id: string | null
  trigger: string
  attempt_count: number
  next_attempt_at: string | null
  decision: {
    outcome?: AutomationJobOutcome
    mode?: string
    candidate_count?: number
    selected_title?: string | null
    selected_score?: number | null
    rejected?: Array<{ candidate_id: string | null; title: string; reasons: string[] }>
    download_skipped?: string
    download_state?: DailyDownloadState
  }
  error_message: string | null
  created_at: string
  finished_at: string | null
  superseded_at: string | null
}

export type AutomationRunState = 'PENDING' | 'RUNNING' | 'SUCCEEDED' | 'FAILED'

export interface AutomationRun {
  id: string
  trigger: string
  state: AutomationRunState
  created: number
  succeeded: number
  failed: number
  deferred: number
  outcomes?: AutomationOutcomeCounts
  error_message: string | null
  created_at: string
  started_at: string | null
  finished_at: string | null
}

export type AutomationRunPage = Page<AutomationRun>

export type AutomationJobPage = Page<AutomationJob>

export interface StatsTrendPoint {
  date: string
  total: number
  succeeded: number
  success_rate: number | null
}

export interface StatsSiteLatency {
  site_id: string
  searches: number
  average_seconds: number
  slowest_seconds: number
}

export interface StatsRun {
  id: string
  trigger: string
  state: AutomationRunState
  created_count: number
  succeeded_count: number
  outcomes?: AutomationRun['outcomes']
  failed_count: number
  deferred_count: number
  created_at: string
  duration_seconds: number | null
}

export interface AutomationStats {
  issues?: MonitoringIssues
  window_days: number
  generated_at: string
  search_trend: StatsTrendPoint[]
  site_latency: StatsSiteLatency[]
  recent_runs: StatsRun[]
  library_coverage: {
    total: number
    covered: number
    coverage_rate: number | null
    by_state: Record<string, number>
  }
  download_health: {
    total: number
    errored: number
    by_state: Record<string, number>
  }
}

export interface ScoreBucket {
  low: number
  high: number
  count: number
}

export interface ScoreDistribution {
  window_days: number
  total: number
  buckets: ScoreBucket[]
}

export interface BulkSubscriptionResult {
  subscribed_total: number
  changed: number
}

export interface QuickFillResult {
  search: DailySearch
  selected_candidate_id: string | null
  download: DailyDownload | null
  rejected: DailyRejectedCandidate[]
}

export type DownloadCleanupState = 'NONE' | 'MARKED' | 'DELETED' | 'VANISHED' | 'HELD'

export type ImportLineStatus =
  | 'MATCHED'
  | 'AMBIGUOUS'
  | 'NOT_MISSING'
  | 'DOWNLOADING'
  | 'NOT_FOUND'
  | 'DUPLICATE'

export interface ImportMediaChoice {
  media_id: string
  title: string
  original_title: string | null
  year: number | null
  media_type: DailyMediaType
  tmdb_id: number | null
  // Already in the library: downloading it makes a deliberate second copy.
  in_library?: boolean
}

/** One pasted line and the missing title it was taken to mean. */
export interface ImportMatchLine {
  raw: string
  status: ImportLineStatus
  media: ImportMediaChoice | null
  // For AMBIGUOUS: what the operator picks from.
  choices: ImportMediaChoice[]
  note: string | null
}

export interface ImportMatchResult {
  lines: ImportMatchLine[]
  truncated: boolean
}

export type ImportOutcome =
  | 'PENDING'
  | 'RUNNING'
  | 'DOWNLOADED'
  | 'ALREADY_PRESENT'
  | 'NO_CANDIDATE'
  | 'FAILED'
  | 'CANCELLED'

export interface ImportBatchItem {
  media_id: string
  title: string
  outcome: ImportOutcome
  message: string | null
  selected_title: string | null
  download_id: string | null
}

export interface ImportBatch {
  id: string
  state: 'IDLE' | 'RUNNING' | 'FINISHED' | 'CANCELLED'
  started_by: string | null
  started_at: string | null
  finished_at: string | null
  cancel_requested: boolean
  items: ImportBatchItem[]
}

/** The space-reclaim part of the policy, saved on its own page. */
export type CleanupPolicy = Pick<
  AutomationPolicy,
  | 'cleanup_enabled'
  | 'cleanup_dry_run'
  | 'cleanup_after_days'
  | 'cleanup_min_seeding_days'
  | 'cleanup_grace_days'
  | 'cleanup_require_library_confirmed'
  | 'cleanup_daily_limit'
  | 'cleanup_release_backlog'
>

export interface CleanupHoldBulkResult {
  changed: number
  skipped: Array<{ download_id: string; reason: string }>
}

export type ActivityCategory ='download' | 'cleanup' | 'library' | 'search' | 'settings'
export type ActivityTrigger = 'MANUAL' | 'AUTO'

/** One thing that was done: when, by whom, on whose decision, and why. */
export interface ActivityEntry {
  id: string
  created_at: string
  event: string
  category: ActivityCategory
  message: string
  // null on rows written before the actor was recorded.
  actor: string | null
  trigger: ActivityTrigger | null
  reason: string | null
  details: Record<string, unknown>
  media_id: string | null
  media_title: string | null
}

export interface ActivityQuery {
  page?: number
  pageSize?: number
  category?: ActivityCategory
  trigger?: ActivityTrigger
  query?: string
  mediaId?: string
}

export interface CleanupPreviewEntry {
  download_id: string
  media_title: string
  name: string
  size_bytes: number
  completed_at: string | null
  seeding_days: number
  required_seeding_days: number
  cleanup_state: DownloadCleanupState
  deletes_at: string | null
  blocked_reason: string | null
  // Why a HELD download is held: BACKLOG, or MANUAL / TAG_REMOVED when the
  // operator chose to keep it.
  hold_reason?: 'BACKLOG' | 'MANUAL' | 'TAG_REMOVED' | null
}

export interface CleanupPreview {
  enabled: boolean
  dry_run: boolean
  delete_authorized: boolean
  reclaimable_bytes: number
  // What releasing every eligible held download would free.  Held items sit
  // in `items` with cleanup_state 'HELD'.
  held_reclaimable_bytes?: number
  items: CleanupPreviewEntry[]
}
