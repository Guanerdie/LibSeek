<script setup lang="ts">
import { computed, ref } from 'vue'
import { RouterLink } from 'vue-router'
import type { MonitoringIssues } from '../types'
import { formatShanghai, statusLabel } from '../utils/format'

const props = defineProps<{ issues: MonitoringIssues }>()
const groups = {
  pending: { label: '待确认入库', note: '核查媒体库中的季集与命名。下载完成后，影视需从可信的 NextFind 缺失列表中消失，才能确认入库。超过 7 天会标记为超期。' },
  stalled: { label: '下载疑似停滞', note: '下载或排队记录至少 24 小时未更新。请核对下载器进度和最近同步时间。' },
  error: { label: '下载异常', note: '请先核对下载器中的实际状态，提交结果未知时避免重复添加。' },
  sync: { label: '同步与清理', note: '统计最近 7 天的事件。清理跳过时系统会保留文件，可在操作记录查看具体原因。' },
}
type Group = keyof typeof groups
const active = ref<Group>('pending')
const limit = ref(10)
const visible = computed(() => props.issues.items.filter(i => i.kind === active.value))
const events: Record<string, string> = {
  NEXTFIND_SYNCED: '缺失列表同步成功',
  AUTOMATION_SYNC_FAILED: '自动同步失败',
  DOWNLOAD_CLEANUP_SKIPPED: '清理跳过',
  DOWNLOAD_SUBMITTED: '新增下载提交',
}
function count(key: Group) {
  if (key === 'sync') return (props.issues.events.AUTOMATION_SYNC_FAILED?.count ?? 0) +
    (props.issues.events.DOWNLOAD_CLEANUP_SKIPPED?.count ?? 0)
  return props.issues.items.filter(i => i.kind === key).length
}
</script>

<template>
  <section class="panel issue-center" aria-label="入库异常中心">
    <header class="section-heading">
      <div><span class="eyebrow">FOLLOW-UP</span><h2>入库异常中心</h2></div>
      <span class="muted">最近提交下载 {{ formatShanghai(issues.last_submission) }}</span>
    </header>
    <div class="groups">
      <button
        v-for="(group, key) in groups" :key="key" type="button"
        :aria-pressed="active === key" @click="active = key; limit = 10"
      >
        {{ group.label }} <strong>{{ count(key) }}</strong>
      </button>
    </div>
    <p class="muted">{{ groups[active].note }}</p>
    <template v-if="active === 'sync'">
      <div v-for="(label, event) in events" :key="event" class="issue-row">
        <strong>{{ label }}</strong>
        <span>{{ issues.events[event]?.count ?? 0 }} 次</span>
        <span class="muted">{{ formatShanghai(issues.events[event]?.latest) }}</span>
      </div>
      <RouterLink to="/activity">查看操作记录 →</RouterLink>
    </template>
    <template v-else>
      <p v-if="!visible.length" class="muted">当前没有这类异常。</p>
      <div v-for="item in visible.slice(0, limit)" :key="item.media_id" class="issue-row">
        <RouterLink :to="'/library/' + item.media_id + '/resources'">{{ item.title }}</RouterLink>
        <span>{{ statusLabel(item.state) }} · {{ (item.progress * 100).toFixed(1) }}%
          <b v-if="item.marked" class="danger-text">已标记清理</b>
        </span>
        <span :class="item.hours >= 168 ? 'warning-text' : 'muted'">
          {{ formatShanghai(item.since) }} · {{ item.hours >= 24 ? Math.floor(item.hours / 24) + ' 天' : item.hours + ' 小时' }}
          {{ active === 'pending' && item.hours >= 168 ? '超期' : '' }}
        </span>
      </div>
      <button v-if="visible.length > limit" class="button small" type="button" @click="limit += 20">显示更多</button>
      <RouterLink to="/downloads">查看下载任务 →</RouterLink>
    </template>
  </section>
</template>

<style scoped>
.issue-center{display:grid;gap:12px;margin-bottom:24px}
.issue-center h2,.issue-center p{margin:0}
.issue-center a{color:var(--blue);overflow-wrap:anywhere}
.groups{display:flex;flex-wrap:wrap;gap:8px}
.groups button{display:flex;align-items:center;gap:10px;font-size:12px;color:var(--muted);padding:9px 12px;background:transparent;border:1px solid var(--line);border-radius:9px}
.groups button[aria-pressed=true]{color:var(--blue);border-color:currentColor;background:var(--accent-soft)}
.issue-row{display:grid;grid-template-columns:minmax(0,1fr) minmax(150px,auto) minmax(205px,auto);align-items:center;gap:16px;padding-top:10px;border-top:1px solid var(--line);font-size:12px}
@media(max-width:760px){.issue-row{grid-template-columns:1fr;gap:5px}.groups{display:grid;grid-template-columns:1fr 1fr}.groups button{justify-content:space-between;padding:8px}}
</style>
