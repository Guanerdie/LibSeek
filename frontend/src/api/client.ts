import type {
  ActivityEntry,
  ActivityQuery,
  AuthSetupStatus,
  AutomationJob,
  AutomationJobPage,
  AutomationPolicy,
  AutomationRun,
  AutomationRunPage,
  AutomationStats,
  BulkSubscriptionResult,
  CleanupHoldBulkResult,
  CleanupPolicy,
  CleanupPreview,
  ConfigurationSnapshot,
  ConfigurationTestResult,
  ConfigurationUpdateRequest,
  CsrfResponse,
  DailyDownload,
  DailyDownloadState,
  DailyMedia,
  DailyMediaDetail,
  DailyMediaPage,
  DailyMediaQuery,
  DailySearch,
  ImportBatch,
  ImportMatchResult,
  LibrarySyncStatus,
  LoginResponse,
  Page,
  Principal,
  QuickFillResult,
  ScoreDistribution,
  SelectionRules,
  SimulationResult,
} from '../types'

interface ErrorPayload {
  error_code?: string
  message?: string
}

type UnauthorizedHandler = (error: ApiError) => void

let csrfToken: string | null = null
let unauthorizedHandler: UnauthorizedHandler | null = null

export class ApiError extends Error {
  constructor(
    public readonly errorCode: string,
    message: string,
    public readonly status: number,
  ) {
    super(message)
    this.name = 'ApiError'
  }
}

export function setApiCsrfToken(token: string | null): void {
  csrfToken = token
}

export function setUnauthorizedHandler(handler: UnauthorizedHandler | null): void {
  unauthorizedHandler = handler
}

async function request<T>(
  path: string,
  init?: RequestInit,
  options?: { csrf?: 'required' | 'omit' },
): Promise<T> {
  const method = (init?.method ?? 'GET').toUpperCase()
  const mutatesState = !['GET', 'HEAD', 'OPTIONS'].includes(method)
  const requiresCsrf = mutatesState && options?.csrf !== 'omit'
  if (requiresCsrf && !csrfToken) {
    throw new ApiError('CSRF_TOKEN_REQUIRED', '状态变更请求缺少 CSRF 令牌', 0)
  }

  const headers = new Headers(init?.headers)
  if (!headers.has('Accept')) headers.set('Accept', 'application/json')
  if (requiresCsrf && csrfToken) headers.set('X-CSRF-Token', csrfToken)

  let response: Response
  try {
    response = await fetch(path, { ...init, headers, credentials: 'same-origin' })
  } catch (caught) {
    if (caught instanceof Error && caught.name === 'AbortError') throw caught
    throw new ApiError('NETWORK_ERROR', '无法连接后端服务', 0)
  }
  if (!response.ok) {
    let payload: ErrorPayload = {}
    try {
      payload = (await response.json()) as ErrorPayload
    } catch {
      // Ignore untrusted non-JSON error bodies.
    }
    const error = new ApiError(
      payload.error_code ?? 'API_ERROR',
      payload.message ?? '请求失败',
      response.status,
    )
    if (response.status === 401 && error.errorCode !== 'AUTH_LOGIN_FAILED') {
      unauthorizedHandler?.(error)
    }
    throw error
  }
  if (response.status === 204) return undefined as T
  return (await response.json()) as T
}

function queryString(values: Record<string, string | number | undefined>): string {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(values)) {
    if (value !== undefined && value !== '') params.set(key, String(value))
  }
  return params.toString()
}

export const authApi = {
  setupStatus: () => request<AuthSetupStatus>('/api/auth/setup-status'),
  setup: (username: string, password: string) =>
    request<LoginResponse>(
      '/api/auth/setup',
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username, password }),
      },
      { csrf: 'omit' },
    ),
  csrf: () => request<CsrfResponse>('/api/auth/csrf'),
  login: (username: string, password: string, remember = false) =>
    request<LoginResponse>('/api/auth/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username, password, remember }),
    }),
  changePassword: (currentPassword: string, newPassword: string) =>
    request<LoginResponse>('/api/auth/password', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
    }),
  me: () => request<Principal>('/api/auth/me'),
  logout: () => request<void>('/api/auth/logout', { method: 'POST' }),
}

export const configurationApi = {
  get: () => request<ConfigurationSnapshot>('/api/configuration'),
  update: (payload: ConfigurationUpdateRequest) =>
    request<ConfigurationSnapshot>('/api/configuration', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),
  testNextFind: () =>
    request<ConfigurationTestResult>('/api/configuration/tests/nextfind', { method: 'POST' }),
  testTmdb: () =>
    request<ConfigurationTestResult>('/api/configuration/tests/tmdb', { method: 'POST' }),
  testOutboundProxy: () =>
    request<ConfigurationTestResult>('/api/configuration/tests/outbound-proxy', {
      method: 'POST',
    }),
  testPtSite: (architecture: string) =>
    request<ConfigurationTestResult>(
      `/api/configuration/tests/pt-sites/${encodeURIComponent(architecture)}`,
      { method: 'POST' },
    ),
  testQbittorrent: () =>
    request<ConfigurationTestResult>('/api/configuration/tests/qbittorrent', {
      method: 'POST',
    }),
}

export const dailyApi = {
  // The sync runs in the background on the server; poll syncStatus until it ends.
  syncMedia: () => request<LibrarySyncStatus>('/api/library/sync', { method: 'POST' }),
  syncStatus: () => request<LibrarySyncStatus>('/api/library/sync'),
  media: (params: DailyMediaQuery = {}) =>
    request<DailyMediaPage>(
      `/api/library?${queryString({
        page: params.page ?? 1,
        page_size: params.pageSize ?? 30,
        state: params.state,
        media_type: params.mediaType,
        region: params.region,
        year: params.year,
        query: params.query,
      })}`,
    ),
  mediaDetail: (mediaId: string) =>
    request<DailyMediaDetail>(`/api/library/${encodeURIComponent(mediaId)}`),
  setSubscription: (mediaId: string, subscribed: boolean) =>
    request<DailyMediaDetail>(
      `/api/library/${encodeURIComponent(mediaId)}/subscription`,
      {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ subscribed }),
      },
    ),
  setSubscriptions: (mediaIds: string[], subscribed: boolean) =>
    request<BulkSubscriptionResult>('/api/library/subscriptions', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ media_ids: mediaIds, subscribed }),
    }),
  setMinimumScore: (mediaId: string, minimumScore: number | null) =>
    request<DailyMediaDetail>(
      `/api/library/${encodeURIComponent(mediaId)}/minimum-score`,
      {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ minimum_score: minimumScore }),
      },
    ),
  identify: (mediaId: string, tmdbId?: number) =>
    request<DailyMedia>(`/api/library/${encodeURIComponent(mediaId)}/identify`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ tmdb_id: tmdbId }),
    }),
  // Without siteIds the server searches the sites the automation policy uses.
  // The search runs in the background; poll search() until it finishes.
  createSearch: (mediaId: string, siteIds?: string[], force = false) =>
    request<DailySearch>(`/api/library/${encodeURIComponent(mediaId)}/searches`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(siteIds ? { site_ids: siteIds, force } : { force }),
    }),
  quickFill: (mediaId: string, force = false) =>
    request<QuickFillResult>(`/api/library/${encodeURIComponent(mediaId)}/quick-fill`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ force }),
    }),
  search: (searchId: string) =>
    request<DailySearch>(`/api/searches/${encodeURIComponent(searchId)}`),
  downloadCandidate: (candidateId: string, confirmWarnings = false) =>
    request<DailyDownload>(`/api/candidates/${encodeURIComponent(candidateId)}/download`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ confirm_warnings: confirmWarnings }),
    }),
  retryDownload: (downloadId: string) =>
    request<DailyDownload>(`/api/downloads/${encodeURIComponent(downloadId)}/retry`, {
      method: 'POST',
    }),
  downloads: (
    params: { page?: number; pageSize?: number; state?: DailyDownloadState } = {},
  ) =>
    request<Page<DailyDownload>>(
      `/api/downloads?${queryString({
        page: params.page ?? 1,
        page_size: params.pageSize ?? 30,
        state: params.state,
      })}`,
    ),
  syncDownloads: () =>
    request<{ created: number; updated: number }>('/api/downloads/sync', { method: 'POST' }),
  cleanupPreview: () => request<CleanupPreview>('/api/downloads/cleanup-preview'),
  // held=true keeps the download out of automatic cleanup; false lets it back in.
  setCleanupHold: (downloadId: string, held: boolean) =>
    request<DailyDownload>(`/api/downloads/${encodeURIComponent(downloadId)}/cleanup-hold`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ held }),
    }),
  // Bulk import: match pasted lines against the missing list, then download
  // the chosen titles in the background; poll importStatus until it ends.
  importMatch: (text: string) =>
    request<ImportMatchResult>('/api/library/import/match', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }),
    }),
  // existingIds: the ones already in the library that were asked for anyway.
  importStart: (mediaIds: string[], existingIds: string[] = []) =>
    request<ImportBatch>('/api/library/import', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ media_ids: mediaIds, existing_ids: existingIds }),
    }),
  importStatus: () => request<ImportBatch>('/api/library/import'),
  importCancel: () => request<ImportBatch>('/api/library/import/cancel', { method: 'POST' }),
  setCleanupHolds: (downloadIds: string[], held: boolean) =>
    request<CleanupHoldBulkResult>('/api/downloads/cleanup-hold', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ download_ids: downloadIds, held }),
    }),
}

export const activityApi = {
  list: (params: ActivityQuery = {}) =>
    request<Page<ActivityEntry>>(
      `/api/activity?${queryString({
        page: params.page ?? 1,
        page_size: params.pageSize ?? 30,
        category: params.category,
        trigger: params.trigger,
        query: params.query,
        media_id: params.mediaId,
      })}`,
    ),
}

export const automationApi = {
  policy: () => request<AutomationPolicy>('/api/automation/policy'),
  // The server changes only the fields it is sent, so the automation page and
  // the cleanup page each save their own half and cannot undo the other's.
  updatePolicy: (
    payload: Omit<AutomationPolicy, 'updated_at' | 'last_run_at' | keyof CleanupPolicy>,
  ) =>
    request<AutomationPolicy>('/api/automation/policy', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),
  updateCleanupPolicy: (payload: CleanupPolicy) =>
    request<AutomationPolicy>('/api/automation/policy', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),
  jobs: (params: { page?: number; pageSize?: number } = {}) =>
    request<AutomationJobPage>(
      `/api/automation/jobs?${queryString({
        page: params.page ?? 1,
        page_size: params.pageSize ?? 30,
      })}`,
    ),
  runs: (params: { page?: number; pageSize?: number } = {}) =>
    request<AutomationRunPage>(
      `/api/automation/runs?${queryString({
        page: params.page ?? 1,
        page_size: params.pageSize ?? 10,
      })}`,
    ),
  runJobs: (runId: string, params: { page?: number; pageSize?: number } = {}) =>
    request<AutomationJobPage>(
      `/api/automation/runs/${encodeURIComponent(runId)}/jobs?${queryString({
        page: params.page ?? 1,
        page_size: params.pageSize ?? 10,
      })}`,
    ),
  run: () => request<AutomationRun>('/api/automation/runs', { method: 'POST' }),
  latestRun: async (): Promise<AutomationRun | null> => {
    try {
      return await request<AutomationRun | null>('/api/automation/runs/latest')
    } catch (caught) {
      if (caught instanceof ApiError && caught.status === 404) return null
      throw caught
    }
  },
  runStatus: (runId: string) =>
    request<AutomationRun>(`/api/automation/runs/${encodeURIComponent(runId)}`),
  retry: (jobId: string) =>
    request<AutomationJob>(`/api/automation/jobs/${encodeURIComponent(jobId)}/retry`, {
      method: 'POST',
    }),
}

export const statsApi = {
  simulate: (rules: SelectionRules & { window_days: number }) =>
    request<SimulationResult>('/api/automation/simulate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(rules),
    }),
  overview: () => request<AutomationStats>('/api/stats'),
  scoreDistribution: () =>
    request<ScoreDistribution>('/api/automation/score-distribution'),
}
