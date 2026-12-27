<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { ApiError, statsApi } from '../api/client'
import type { SelectionRules, SimulationResult } from '../types'
import { formatShanghai } from '../utils/format'

const props = defineProps<{ revision: number; rules: SelectionRules }>()
const emit = defineEmits<{ apply: [rules: SelectionRules] }>()
const bands = ['2000 年前', '2000–2010', '2011–2015', '2016–2020', '2021 年起']
const days = ref(7)
const draft = ref<SelectionRules>({ ...props.rules })
const result = ref<SimulationResult | null>(null)
const loading = ref(false)
const error = ref('')
const applied = ref(false)
const showAll = ref(false)
let requestId = 0
const valid = computed(() =>
  [draft.value.minimum_score, ...draft.value.era_scores].every(n => Number.isFinite(n) && n >= 0 && n <= 1) &&
  Number.isFinite(draft.value.scarcity_discount) && draft.value.scarcity_discount >= 0 &&
  draft.value.scarcity_discount <= 0.1,
)
const rows = computed(() => [...(result.value?.items ?? [])].sort((a, b) =>
  Number(b.current !== b.proposed) - Number(a.current !== a.proposed) ||
  (b.best_score ?? -1) - (a.best_score ?? -1)))
function reset() {
  draft.value = { ...props.rules, era_scores: [...props.rules.era_scores] }
}
watch(() => props.revision, reset, { immediate: true })
watch(() => props.rules.minimum_score, value => { draft.value.minimum_score = value })
watch([draft, days], () => {
  requestId++
  loading.value = false
  result.value = null
  applied.value = false
  showAll.value = false
  error.value = ''
}, { deep: true, flush: 'sync' })
async function preview() {
  if (!valid.value || loading.value) return
  const id = ++requestId
  loading.value = true
  result.value = null
  error.value = ''
  try {
    const data = await statsApi.simulate({ ...draft.value, window_days: days.value })
    if (id === requestId) result.value = data
  } catch (e) {
    if (id === requestId) error.value = e instanceof ApiError ? e.message : '模拟失败，请稍后重试'
  } finally {
    if (id === requestId) loading.value = false
  }
}
function apply() {
  emit('apply', { ...draft.value, era_scores: [...draft.value.era_scores] })
  applied.value = true
}
</script>

<template>
  <section class="sim" aria-label="策略模拟器" @keydown.enter.prevent>
    <div class="section-heading">
      <div>
        <h3>用历史搜索试算</h3>
        <p class="muted">沿用已保存的范围和其他筛选条件，每部只取最近一次成功搜索。仅使用历史评分，不访问站点、不下载。</p>
      </div>
      <button type="button" class="button small" @click="reset">恢复表单值</button>
    </div>
    <div class="configuration-field-grid three-fields">
      <label>回看时间<select v-model.number="days"><option :value="7">最近 7 天</option><option :value="30">最近 30 天</option></select></label>
      <label>基础最低分<input v-model.number="draft.minimum_score" form="simulation-only" type="number" min="0" max="1" step="0.01" /></label>
      <label>连续 3 次未匹配后降低分数<input v-model.number="draft.scarcity_discount" form="simulation-only" type="number" min="0" max="0.1" step="0.01" /></label>
    </div>
    <div class="toggles">
      <label><input type="checkbox" :checked="draft.era_scores.length > 0" @change="draft.era_scores = draft.era_scores.length ? [] : [0.4, 0.45, 0.5, 0.55, 0.6]" /> 分年代设置最低分</label>
      <label><input v-model="draft.verify_episode_ranges" type="checkbox" /> 核验连续集号整季包</label>
    </div>
    <div v-if="draft.era_scores.length" class="configuration-field-grid bands">
      <label v-for="(band, i) in bands" :key="band">{{ band }}
        <input v-model.number="draft.era_scores[i]" form="simulation-only" type="number" min="0" max="1" step="0.01" />
      </label>
    </div>
    <p class="muted">单片设置优先。年份未知用基础分。连续未匹配只减一次，最多 0.10 分。连续集号须与已播完的季集总数一致，提交前再核验视频文件。</p>
    <div class="actions">
      <button type="button" class="button primary" :disabled="loading || !valid" @click="preview">{{ loading ? '正在模拟…' : '运行模拟' }}</button>
      <span v-if="!valid" class="warning-text">评分须为 0 至 1，降幅须为 0 至 0.10。</span>
      <span v-else class="muted">试算不会修改当前策略。</span>
    </div>
    <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
    <div v-if="result" class="report" aria-live="polite">
      <div class="actions">
        <h3>可选 {{ result.current }} → {{ result.proposed }} 部</h3>
        <span class="success-text">新增 {{ result.gained }}</span>
        <span class="warning-text">减少 {{ result.lost }}</span>
        <span class="muted">{{ formatShanghai(result.generated_at) }}</span>
      </div>
      <div class="flow">
        <div v-for="[label, n] in [['历史样本', result.searched], ['搜到资源', result.with_results], ['通过非评分条件', result.eligible], ['满足模拟门槛', result.proposed]]" :key="label">
          <span>{{ label }}</span><strong>{{ n }} 部</strong>
          <div class="progress-track"><span :style="{width: (100 * Number(n) / Math.max(1, result.searched)) + '%'}" /></div>
        </div>
      </div>
      <p class="muted">已排除 {{ result.covered }} 部有下载覆盖的影视。样本中 {{ result.cooling }} 部冷却中。未计算实时做种、文件核验、预算和排队，结果仅供选种参考。</p>
      <div v-if="Object.keys(result.reasons).length" class="reasons">
        <span v-for="(count, reason) in result.reasons" :key="reason">{{ reason }} · {{ count }} 部</span>
      </div>
      <p v-if="Object.keys(result.reasons).length" class="muted">同一部影视可有多个未通过原因。</p>
      <div v-if="rows.length" class="samples">
        <div v-for="item in rows.slice(0, showAll ? rows.length : 6)" :key="item.media_id">
          <RouterLink :to="'/library/' + item.media_id + '/resources'">{{ item.title }} · {{ item.year ?? '年份未知' }}</RouterLink>
          <span>最高 {{ item.best_score?.toFixed(4) ?? '—' }} / 门槛 {{ item.threshold }}{{ item.override ? '（单片）' : '' }}</span>
          <b :class="item.proposed ? 'success-text' : 'warning-text'">{{ item.proposed ? (item.current ? '仍可选' : '新增') : (item.current ? '不再可选' : '低于门槛') }}</b>
        </div>
        <button v-if="rows.length > 6" type="button" class="button small" @click="showAll = !showAll">{{ showAll ? '收起' : '查看全部 ' + rows.length + ' 部' }}</button>
      </div>
      <div class="actions">
        <button type="button" class="button" @click="apply">填入策略表单</button>
        <span :class="applied ? 'warning-text' : 'muted'">{{ applied ? '已填入，尚未保存。' : '只填入评分与整季规则。' }}保存策略或立即运行后生效。</span>
      </div>
    </div>
  </section>
</template>

<style scoped>
.sim,.report{display:grid;gap:16px;min-width:0}
.sim h3,.sim p{margin:0}
.sim p{font-size:12px;line-height:1.7}
.toggles,.actions,.reasons{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.toggles label{display:flex;align-items:center;gap:6px}
.sim .bands{grid-template-columns:repeat(auto-fit,minmax(114px,1fr))}
.report{padding-top:18px;border-top:1px solid var(--line)}
.flow{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:12px}
.flow>div{display:grid;gap:7px;padding:14px;border:1px solid var(--line);border-radius:12px;color:var(--muted)}
.flow strong{font-size:20px;color:var(--text)}
.flow .progress-track span{background:var(--blue)}
.reasons span{font-size:12px;background:var(--accent-soft);padding:5px 10px;border-radius:7px}
.samples{max-height:360px;overflow:auto}
.samples>div{display:grid;grid-template-columns:minmax(0,1fr) auto 80px;gap:12px;padding:10px 0;border-bottom:1px solid var(--line)}
.samples a{overflow-wrap:anywhere;color:var(--blue)}
@media(max-width:720px){.samples>div,.sim .three-fields{grid-template-columns:1fr;gap:6px}}
</style>
