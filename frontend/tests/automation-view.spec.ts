import { config, flushPromises, mount, RouterLinkStub } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { AutomationJob, AutomationPolicy, AutomationRun } from '../src/types'
import AutomationView from '../src/views/AutomationView.vue'

// The view is mounted without a router; the stub keeps in-app links inspectable.
config.global.stubs = { ...config.global.stubs, RouterLink: RouterLinkStub }

const mocks = vi.hoisted(() => ({
  simulate: vi.fn(),
  scoreDistribution: vi.fn(),
  policy: vi.fn(),
  updatePolicy: vi.fn(),
  jobs: vi.fn(),
  run: vi.fn(),
  latestRun: vi.fn(),
  runStatus: vi.fn(),
  retry: vi.fn(),
  media: vi.fn(),
  cleanupPreview: vi.fn(),
  setCleanupHold: vi.fn(),
}))

vi.mock('../src/api/client', () => ({
  ApiError: class MockApiError extends Error {},
  automationApi: mocks,
  dailyApi: {
    media: mocks.media,
    cleanupPreview: mocks.cleanupPreview,
    setCleanupHold: mocks.setCleanupHold,
  },
  statsApi: { scoreDistribution: mocks.scoreDistribution, simulate: mocks.simulate },
}))

const policy: AutomationPolicy = {
  enabled: true,
  dry_run: true,
  auto_identify: true,
  scope_mode: 'filters',
  regions: [],
  years: [2026],
  selected_media_ids: [],
  site_ids: ['avistaz'],
  media_types: ['movie', 'tv'],
  minimum_score: 0.7,
  minimum_seeders: 1,
  max_size_bytes: null,
  allow_warnings: false,
  interval_minutes: 60,
  retry_delay_minutes: 30,
  max_attempts: 3,
  daily_download_limit: 3,
  daily_download_bytes: null,
  cooldown_tier_1_hours: 24,
  cooldown_tier_2_hours: 72,
  cooldown_tier_3_hours: 168,
  variety_recent_episodes: 5,
  automate_variety: false,
  weight_resolution: 44,
  weight_size: 24,
  weight_source: 12,
  weight_seeders: 13,
  weight_promotion: 3,
  seeder_floor: 3,
  cleanup_enabled: false,
  cleanup_dry_run: true,
  cleanup_after_days: 10,
  cleanup_min_seeding_days: 10,
  cleanup_grace_days: 2,
  cleanup_require_library_confirmed: true,
  cleanup_daily_limit: 20,
  cleanup_release_backlog: false,
  updated_at: '2026-08-23T00:00:00Z',
  last_run_at: null,
}

function automationRun(overrides: Partial<AutomationRun> = {}): AutomationRun {
  return {
    id: 'run-1',
    trigger: 'manual',
    state: 'PENDING',
    created: 0,
    succeeded: 0,
    failed: 0,
    deferred: 0,
    error_message: null,
    created_at: '2026-08-25T00:00:00Z',
    started_at: null,
    finished_at: null,
    ...overrides,
  }
}

function automationJob(overrides: Partial<AutomationJob> = {}): AutomationJob {
  return {
    id: 'job-1',
    run_id: 'run-old',
    media_id: 'media-1',
    media_title: 'Retry Movie',
    state: 'FAILED',
    search_id: null,
    selected_candidate_id: null,
    download_id: null,
    retry_of_job_id: null,
    trigger: 'manual',
    attempt_count: 1,
    next_attempt_at: null,
    decision: {},
    error_message: 'PT 搜索失败',
    created_at: '2026-08-25T00:00:00Z',
    finished_at: '2026-08-25T00:00:01Z',
    superseded_at: null,
    ...overrides,
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  mocks.scoreDistribution.mockResolvedValue({
    window_days: 30,
    total: 100,
    buckets: [
      { low: 0.5, high: 0.55, count: 40 },
      { low: 0.55, high: 0.6, count: 30 },
      { low: 0.6, high: 0.65, count: 20 },
      { low: 0.65, high: 0.7, count: 10 },
    ],
  })
  mocks.policy.mockResolvedValue(policy)
  mocks.updatePolicy.mockImplementation(async (payload) => ({
    ...policy,
    ...payload,
  }))
  mocks.jobs.mockResolvedValue({ items: [], total: 0, page: 1, page_size: 30 })
  mocks.latestRun.mockResolvedValue(null)
  mocks.media.mockResolvedValue({
    items: [], total: 0, page: 1, page_size: 100,
    filter_options: { media_types: [], regions: [], states: [], years: [2026, 2025, 2024] },
  })
})

afterEach(() => {
  vi.useRealTimers()
})

describe('automation run links', () => {
  it('keeps replay changes isolated until explicitly applied and saved', async () => {
    mocks.simulate.mockResolvedValueOnce({
      window_days: 7, generated_at: '2026-12-27T03:00:00Z', searched: 3, with_results: 2,
      eligible: 1, current: 0, proposed: 1, gained: 1, lost: 0, cooling: 1, covered: 0,
      items: [], reasons: { '仅评分不足': 1 },
    })
    const wrapper = mount(AutomationView)
    await flushPromises()
    await wrapper.findAll('.tab-button')[4]!.trigger('click')
    const panel = wrapper.get('.sim')
    await panel.get('input[type="number"]').setValue(0.45)
    await panel.get('input[type="checkbox"]').setValue(true)
    await panel.get('button.primary').trigger('click')
    await flushPromises()
    expect(mocks.simulate).toHaveBeenCalledWith(expect.objectContaining({
      minimum_score: 0.45, window_days: 7, era_scores: [0.4, 0.45, 0.5, 0.55, 0.6],
    }))
    expect(panel.text()).toContain('可选 0 → 1 部')
    expect(mocks.updatePolicy).not.toHaveBeenCalled()
    expect(mocks.run).not.toHaveBeenCalled()
    expect(wrapper.get('input[name="minimum_score"]').element).toHaveProperty('value', '0.7')
    await panel.get('.report button').trigger('click')
    expect(mocks.updatePolicy).not.toHaveBeenCalled()
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(mocks.updatePolicy).toHaveBeenCalledWith(expect.objectContaining({
      minimum_score: 0.45, era_scores: [0.4, 0.45, 0.5, 0.55, 0.6],
    }))
    expect(panel.find('.report').exists()).toBe(false)
  })

  it('shows downloads, pre-search skips, and searches without conflating success with downloads', async () => {
    mocks.latestRun.mockResolvedValue(automationRun({
      state: 'SUCCEEDED', created: 5, succeeded: 4, failed: 1,
      outcomes: {
        downloaded: 1, existing_download: 12, awaiting_library: 8,
        no_match: 2, dry_run: 1, skipped: 0, unknown: 0,
      },
    }))
    const wrapper = mount(AutomationView)
    await flushPromises()

    const summary = wrapper.get('.automation-run-progress')
    expect(summary.text()).toContain('已完成 5 / 5 项')
    expect(summary.text()).toContain('新增下载 1 项')
    expect(summary.text()).toContain('已有下载跳过 12 项')
    expect(summary.text()).toContain('待入库核查 8 项')
    expect(summary.text()).toContain('未匹配 2 项')
    expect(summary.text()).toContain('演练 1 项')
    expect(summary.text()).toContain('失败 1 项')
    expect(summary.text()).not.toContain('成功 4 项')
    wrapper.unmount()
  })

  it('labels an existing download as skipped in the compatibility job list', async () => {
    mocks.jobs.mockResolvedValue({
      items: [automationJob({ state: 'SUCCEEDED', outcome: 'existing_download', error_message: null })],
      total: 1, page: 1, page_size: 30,
    })
    const wrapper = mount(AutomationView)
    await flushPromises()

    expect(wrapper.get('.download-card').text()).toContain('已有下载跳过')
    wrapper.unmount()
  })

  it('opens the current run inside the app instead of reloading the page', async () => {
    mocks.latestRun.mockResolvedValue(
      automationRun({
        state: 'SUCCEEDED',
        created: 2,
        succeeded: 2,
        finished_at: '2026-08-25T00:01:00Z',
      }),
    )
    const wrapper = mount(AutomationView)
    await flushPromises()

    const link = wrapper
      .findAllComponents(RouterLinkStub)
      .find((item) => item.text() === '查看任务')
    expect(link?.props('to')).toBe('/automation/runs/run-1')
    wrapper.unmount()
  })
})

describe('automation settings', () => {
  it('requires an explicit policy change before live automatic downloads are requested', async () => {
    const wrapper = mount(AutomationView)
    await flushPromises()

    await wrapper.get('input[name="dry_run"]').setValue(false)
    await wrapper.get('input[name="interval_minutes"]').setValue(120)
    await wrapper.get('input[name="daily_download_limit"]').setValue(2)
    await wrapper.get('form[aria-labelledby="automation-policy-title"]').trigger('submit')
    await flushPromises()

    expect(mocks.updatePolicy).toHaveBeenCalledWith(
      expect.objectContaining({
        enabled: true,
        dry_run: false,
        interval_minutes: 120,
        daily_download_limit: 2,
      }),
    )
    expect(wrapper.text()).toContain('ENABLE_QB_WRITE')
  })

  it('saves the cooldown ladder the operator typed', async () => {
    const wrapper = mount(AutomationView)
    await flushPromises()

    await wrapper.get('input[name="cooldown_tier_1_hours"]').setValue(12)
    await wrapper.get('input[name="cooldown_tier_2_hours"]').setValue(48)
    await wrapper.get('input[name="cooldown_tier_3_hours"]').setValue(96)
    await wrapper.get('form[aria-labelledby="automation-policy-title"]').trigger('submit')
    await flushPromises()

    expect(mocks.updatePolicy).toHaveBeenCalledWith(
      expect.objectContaining({
        cooldown_tier_1_hours: 12,
        cooldown_tier_2_hours: 48,
        cooldown_tier_3_hours: 96,
      }),
    )
  })

  it('saves the selected automation years', async () => {
    const wrapper = mount(AutomationView)
    await flushPromises()

    const from = wrapper.get<HTMLSelectElement>('select[name="year_from"]')
    const to = wrapper.get<HTMLSelectElement>('select[name="year_to"]')
    expect(from.element.value).toBe('2026')
    expect(to.element.value).toBe('2026')

    // A range is saved as every year in it.
    await from.setValue(2024)
    await wrapper.get('form[aria-labelledby="automation-policy-title"]').trigger('submit')
    await flushPromises()

    expect(mocks.updatePolicy).toHaveBeenLastCalledWith(
      expect.objectContaining({ years: [2026, 2025, 2024] }),
    )

    // Either end set to "no limit" clears the whole restriction.
    await to.setValue(null)
    expect(from.element.selectedOptions[0].text).toBe('不限')
    await wrapper.get('form[aria-labelledby="automation-policy-title"]').trigger('submit')
    await flushPromises()

    expect(mocks.updatePolicy).toHaveBeenLastCalledWith(expect.objectContaining({ years: [] }))
  })

  it('places the search strategy before the run history', async () => {
    const wrapper = mount(AutomationView)
    await flushPromises()

    const form = wrapper.get('form[aria-labelledby="automation-policy-title"]')
    const history = wrapper.get('.automation-history')
    expect(form.element.compareDocumentPosition(history.element) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('leaves variety out of automation unless the switch is on', async () => {
    const wrapper = mount(AutomationView)
    await flushPromises()

    const box = wrapper.get('input[name="automate_variety"]')
    expect((box.element as HTMLInputElement).checked).toBe(false)
    // The episode window is meaningless while variety is excluded.
    expect(
      (wrapper.get('input[name="variety_recent_episodes"]').element as HTMLInputElement).disabled,
    ).toBe(true)

    await wrapper.get('form[aria-labelledby="automation-policy-title"]').trigger('submit')
    await flushPromises()

    expect(mocks.updatePolicy).toHaveBeenCalledWith(
      expect.objectContaining({ automate_variety: false }),
    )
  })

  it('saves how many latest variety episodes to chase', async () => {
    const wrapper = mount(AutomationView)
    await flushPromises()

    await wrapper.get('input[name="automate_variety"]').setValue(true)
    await wrapper.get('input[name="variety_recent_episodes"]').setValue(3)
    await wrapper.get('form[aria-labelledby="automation-policy-title"]').trigger('submit')
    await flushPromises()

    expect(mocks.updatePolicy).toHaveBeenCalledWith(
      expect.objectContaining({ variety_recent_episodes: 3 }),
    )
  })

  it('lets the variety window be switched off entirely', async () => {
    const wrapper = mount(AutomationView)
    await flushPromises()

    await wrapper.get('input[name="automate_variety"]').setValue(true)
    await wrapper.get('input[name="variety_recent_episodes"]').setValue(0)
    await wrapper.get('form[aria-labelledby="automation-policy-title"]').trigger('submit')
    await flushPromises()

    expect(mocks.updatePolicy).toHaveBeenCalledWith(
      expect.objectContaining({ variety_recent_episodes: 0 }),
    )
  })

  it('saves the quality weights the operator set', async () => {
    const wrapper = mount(AutomationView)
    await flushPromises()

    await wrapper.get('input[name="weight_resolution"]').setValue(60)
    await wrapper.get('input[name="weight_seeders"]').setValue(5)
    await wrapper.get('input[name="seeder_floor"]').setValue(8)
    await wrapper.get('form[aria-labelledby="automation-policy-title"]').trigger('submit')
    await flushPromises()

    expect(mocks.updatePolicy).toHaveBeenCalledWith(
      expect.objectContaining({
        weight_resolution: 60,
        weight_seeders: 5,
        seeder_floor: 8,
      }),
    )
  })

  it('fills the cooldown ladder from a preset', async () => {
    const wrapper = mount(AutomationView)
    await flushPromises()

    const aggressive = wrapper
      .findAll('.cooldown-presets .button')
      .find((button) => button.text().startsWith('激进'))
    expect(aggressive).toBeDefined()
    await aggressive!.trigger('click')

    expect(
      (wrapper.get('input[name="cooldown_tier_1_hours"]').element as HTMLInputElement).value,
    ).toBe('6')
    expect(
      (wrapper.get('input[name="cooldown_tier_3_hours"]').element as HTMLInputElement).value,
    ).toBe('72')
  })

  it('shows how many candidates the current score threshold lets through', async () => {
    const wrapper = mount(AutomationView)
    await flushPromises()

    // policy.minimum_score is 0.7, so only buckets whose top exceeds it pass.
    // With buckets ending at 0.55/0.6/0.65/0.7 that is none of them.
    expect(wrapper.get('.score-hint').text()).toContain('0')

    await wrapper.get('input[name="minimum_score"]').setValue(0.6)
    await flushPromises()

    // Buckets 0.6-0.65 (20) and 0.65-0.7 (10) now clear the line.
    const hint = wrapper.get('.score-hint').text()
    expect(hint).toContain('30')
    expect(hint).toContain('30%')
  })

  it('draws a bar per score bucket and marks the passing ones', async () => {
    const wrapper = mount(AutomationView)
    await flushPromises()

    await wrapper.get('input[name="minimum_score"]').setValue(0.6)
    await flushPromises()

    const bars = wrapper.findAll('.score-bar')
    expect(bars).toHaveLength(4)
    expect(bars.filter((bar) => bar.classes('is-passing'))).toHaveLength(2)
  })

  it('keeps working when the histogram cannot be loaded', async () => {
    mocks.scoreDistribution.mockRejectedValueOnce(new Error('nope'))
    const wrapper = mount(AutomationView)
    await flushPromises()

    expect(wrapper.find('.score-chart').exists()).toBe(false)
    expect(wrapper.find('input[name="minimum_score"]').exists()).toBe(true)
  })

  it('says how many shows the subscription list holds', async () => {
    const wrapper = mount(AutomationView)
    await flushPromises()

    // The fixture policy is on "filters", so the list is inert and says so.
    expect(wrapper.get('.scope-hint').text()).toContain('不生效')
  })

  it('starts a background run, polls it, and refreshes jobs after completion', async () => {
    vi.useFakeTimers()
    mocks.run.mockResolvedValue(automationRun())
    mocks.runStatus.mockResolvedValue(
      automationRun({
        state: 'SUCCEEDED',
        created: 1,
        deferred: 1,
        started_at: '2026-08-25T00:00:01Z',
        finished_at: '2026-08-25T00:00:03Z',
      }),
    )
    const wrapper = mount(AutomationView)
    await flushPromises()

    await wrapper.get('button.button.primary').trigger('click')
    await flushPromises()

    expect(mocks.updatePolicy).toHaveBeenCalledWith(expect.objectContaining({ dry_run: true }))
    expect(mocks.updatePolicy.mock.invocationCallOrder[0]).toBeLessThan(
      mocks.run.mock.invocationCallOrder[0],
    )
    expect(wrapper.text()).toContain('自动搜索已在后台开始')
    expect(wrapper.text()).toContain('后台执行中…')

    await vi.advanceTimersByTimeAsync(2_000)
    await flushPromises()

    expect(mocks.runStatus).toHaveBeenCalledWith('run-1')
    expect(wrapper.text()).toContain('等待后续执行 1 项')
    expect(mocks.jobs).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('resumes the latest active run when the page is opened', async () => {
    vi.useFakeTimers()
    mocks.latestRun.mockResolvedValue(
      automationRun({ state: 'RUNNING', created: 4, succeeded: 1, started_at: '2026-08-25T00:00:01Z' }),
    )
    mocks.runStatus.mockResolvedValue(
      automationRun({
        state: 'SUCCEEDED',
        created: 4,
        succeeded: 3,
        failed: 1,
        started_at: '2026-08-25T00:00:01Z',
        finished_at: '2026-08-25T00:00:08Z',
      }),
    )

    const wrapper = mount(AutomationView)
    await flushPromises()

    expect(wrapper.text()).toContain('已完成 1 / 4 项')
    expect(wrapper.get('button.button.primary').attributes('disabled')).toBeDefined()

    await vi.advanceTimersByTimeAsync(2_000)
    await flushPromises()

    expect(mocks.runStatus).toHaveBeenCalledWith('run-1')
    expect(wrapper.text()).toContain('自动搜索完成：处理 4 项，结果待核实 3 项，失败 1 项')
    expect(mocks.jobs).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('tracks the new run created by an immediate retry', async () => {
    vi.useFakeTimers()
    const failedJob = automationJob()
    const retryJob = automationJob({
      id: 'job-retry',
      run_id: 'run-retry',
      state: 'PENDING',
      retry_of_job_id: failedJob.id,
      error_message: null,
      finished_at: null,
    })
    mocks.jobs.mockResolvedValueOnce({
      items: [failedJob], total: 1, page: 1, page_size: 30,
    }).mockResolvedValue({
      items: [retryJob, { ...failedJob, superseded_at: '2026-08-25T00:01:00Z' }],
      total: 2,
      page: 1,
      page_size: 30,
    })
    mocks.retry.mockResolvedValue(retryJob)
    mocks.runStatus
      .mockRejectedValueOnce(new Error('temporary read failure'))
      .mockResolvedValue(automationRun({ id: 'run-retry' }))

    const wrapper = mount(AutomationView)
    await flushPromises()
    const retryButton = wrapper.findAll('button').find((button) => button.text() === '重新执行')
    expect(retryButton).toBeDefined()

    await retryButton!.trigger('click')
    await flushPromises()

    expect(mocks.updatePolicy).toHaveBeenCalledWith(expect.objectContaining({ dry_run: true }))
    expect(mocks.updatePolicy.mock.invocationCallOrder[0]).toBeLessThan(
      mocks.retry.mock.invocationCallOrder[0],
    )
    expect(mocks.retry).toHaveBeenCalledWith('job-1')
    expect(mocks.runStatus).toHaveBeenCalledWith('run-retry')
    expect(wrapper.text()).toContain('失败任务已立即开始重试')
    expect(wrapper.text()).toContain('无法读取自动搜索进度，将继续重试')

    await vi.advanceTimersByTimeAsync(2_000)
    await flushPromises()

    expect(mocks.runStatus).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain('后台执行中…')
    wrapper.unmount()
  })

  it('shows one group of settings at a time and saves them all together', async () => {
    mocks.updatePolicy.mockResolvedValue(policy)
    const wrapper = mount(AutomationView)
    await flushPromises()

    const panels = () =>
      wrapper.findAll('.tab-panel').map((panel) => (panel.element as HTMLElement).style.display)
    expect(wrapper.findAll('.tab-button').map((tab) => tab.text())).toEqual([
      '基本',
      '搜索范围',
      '选种标准',
      '高级',
      '策略模拟',
    ])
    expect(panels()).toEqual(['', 'none', 'none', 'none', 'none'])

    await wrapper.findAll('.tab-button')[3]!.trigger('click')
    expect(panels()).toEqual(['none', 'none', 'none', '', 'none'])
    // A field on a tab that is not showing is still part of what gets saved.
    await wrapper.find('input[name="interval_minutes"]').setValue(90)
    await wrapper.findAll('.tab-button')[0]!.trigger('click')
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(mocks.updatePolicy).toHaveBeenCalledWith(
      expect.objectContaining({ interval_minutes: 90, weight_resolution: 44 }),
    )
    wrapper.unmount()
  })

  it('leaves the cleanup settings to the cleanup page', async () => {
    mocks.updatePolicy.mockResolvedValue(policy)
    const wrapper = mount(AutomationView)
    await flushPromises()

    await wrapper.find('form').trigger('submit')
    await flushPromises()

    // Sending them from a form loaded earlier would undo a change made there.
    const sent = mocks.updatePolicy.mock.calls[0]![0] as Record<string, unknown>
    expect(Object.keys(sent).filter((key) => key.startsWith('cleanup_'))).toEqual([])
    expect(wrapper.find('input[name="cleanup_enabled"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('空间清理的设置在「清理」页')
    wrapper.unmount()
  })

  it('stops polling after the page is unmounted', async () => {
    vi.useFakeTimers()
    mocks.latestRun.mockResolvedValue(automationRun({ state: 'RUNNING', created: 2 }))

    const wrapper = mount(AutomationView)
    await flushPromises()
    wrapper.unmount()

    await vi.advanceTimersByTimeAsync(2_000)

    expect(mocks.runStatus).not.toHaveBeenCalled()
  })
})
