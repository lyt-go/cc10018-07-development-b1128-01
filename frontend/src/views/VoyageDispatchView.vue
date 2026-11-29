<template>
  <section class="page" data-module="voyage_dispatch">
    <header class="page-head">
      <div>
        <h2>航次批量派班</h2>
        <p class="page-desc">
          班长为航次一次选定多个采样班次送审，协作单位按航次作业回执接单；跨单位改动会被拦下。
        </p>
      </div>
      <div class="page-actions">
        <label class="inline-field">
          <span>航次</span>
          <select v-model.number="voyageId" data-testid="voyage-select" @change="reload">
            <option v-for="voyage in voyages" :key="voyage.id" :value="voyage.id">
              {{ voyage['航次编号'] }} · {{ voyage['调查海域'] }}
            </option>
          </select>
        </label>
        <button class="btn primary" data-testid="open-dispatch" type="button" @click="openDispatch">
          批量派班
        </button>
      </div>
    </header>

    <p v-if="message" class="notice" :class="{ 'error-text': isError }" data-testid="dispatch-message">
      {{ message }}
    </p>

    <div class="stat-row">
      <article class="stat-card">
        <span class="stat-label">当前安排</span>
        <strong class="stat-value">{{ plan?.batch ? `第 ${plan.batch.revision} 版` : '未送审' }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">已受理班次</span>
        <strong class="stat-value">{{ plan?.accepted_count ?? 0 }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">待处理班次</span>
        <strong class="stat-value">{{ plan?.missing_count ?? 0 }}</strong>
      </article>
    </div>

    <p v-if="plan" class="plan-summary" data-testid="plan-summary">{{ plan.summary }}</p>

    <h3 class="section-title">航次作业安排（班长视角）</h3>
    <table class="data-table">
      <thead>
        <tr>
          <th>班次</th>
          <th>时段</th>
          <th>作业负责人</th>
          <th>协作单位</th>
          <th>状态</th>
          <th>回执</th>
          <th>能否继续领任务</th>
          <th>再申请 / 处理提示</th>
        </tr>
      </thead>
      <tbody>
        <tr
          v-for="shift in plan?.shifts ?? []"
          :key="shift.id"
          :data-testid="`plan-shift-${shift.slot}`"
          :data-status="shift.status"
        >
          <td>{{ shift.slot }}</td>
          <td>{{ shift.start }}-{{ shift.end }}</td>
          <td>{{ shift.responsible_person }}</td>
          <td>{{ shift.unit_name }}</td>
          <td><span class="tag" :class="statusClass(shift.status)">{{ shift.status }}</span></td>
          <td>{{ shift.receipt_no || '—' }}</td>
          <td>{{ shift.can_take_task ? '可以' : '不可以' }}</td>
          <td class="hint-cell">
            <span>{{ shift.reapply_hint }}</span>
            <button
              v-if="shift.reapply_required"
              class="link"
              type="button"
              :data-testid="`reapply-${shift.id}`"
              @click="handleReapply(shift)"
            >
              改派并重新申请
            </button>
          </td>
        </tr>
        <tr v-if="!plan?.shifts?.length">
          <td colspan="8" class="empty-state">本航次还没有当前作业安排，可先批量派班</td>
        </tr>
      </tbody>
    </table>

    <h3 class="section-title">协作台受理</h3>
    <div class="desk-row">
      <label class="inline-field">
        <span>协作单位</span>
        <select v-model.number="deskUnitId" data-testid="desk-unit-select" @change="reloadDesk">
          <option v-for="unit in units" :key="unit.unit_id" :value="unit.unit_id">
            {{ unit.unit_name }}（可用 {{ unit.quota_available }}/{{ unit.quota_total }}）
          </option>
        </select>
      </label>
    </div>
    <table class="data-table">
      <thead>
        <tr>
          <th>航次</th>
          <th>班次</th>
          <th>时段</th>
          <th>作业负责人</th>
          <th>状态</th>
          <th>回执</th>
          <th>可执行操作</th>
        </tr>
      </thead>
      <tbody>
        <tr
          v-for="shift in desk?.shifts ?? []"
          :key="shift.id"
          :data-testid="`desk-shift-${shift.id}`"
          :data-status="shift.status"
        >
          <td>{{ shift.voyage_id ? `#${shift.voyage_id}` : '—' }}</td>
          <td>{{ shift.slot }}</td>
          <td>{{ shift.start }}-{{ shift.end }}</td>
          <td>{{ shift.responsible_person }}</td>
          <td><span class="tag" :class="statusClass(shift.status)">{{ shift.status }}</span></td>
          <td>{{ shift.receipt_no || '—' }}</td>
          <td class="row-actions">
            <button
              v-if="shift.can_accept"
              class="link"
              type="button"
              :data-testid="`accept-${shift.id}`"
              @click="handleAccept(shift)"
            >
              受理
            </button>
            <button
              v-if="shift.status === '已受理'"
              class="link"
              type="button"
              :data-testid="`release-${shift.id}`"
              @click="handleRelease(shift)"
            >
              释放
            </button>
            <button
              v-if="shift.status === '已释放'"
              class="link"
              type="button"
              :data-testid="`restore-${shift.id}`"
              @click="handleRestore(shift)"
            >
              恢复接单
            </button>
            <span v-if="!shift.can_accept && shift.status !== '已受理' && shift.status !== '已释放'" class="muted">
              {{ shift.accept_block_reason || '暂不可受理' }}
            </span>
          </td>
        </tr>
        <tr v-if="!desk?.shifts?.length">
          <td colspan="7" class="empty-state">该单位当前没有指派给本单位的作业班次</td>
        </tr>
      </tbody>
    </table>

    <div v-if="showDispatch" class="modal-backdrop" data-testid="dispatch-modal">
      <form class="modal" @submit.prevent="submitDispatch">
        <h3>为航次批量送审采样班次</h3>
        <p class="muted">
          航次 {{ selectedVoyage?.航次编号 }}；同一航次重复提交只保留一份当前作业安排，已接手的班次不重复占名额。
        </p>
        <table class="data-table compact">
          <thead>
            <tr><th>班次</th><th>开始</th><th>结束</th><th>作业负责人</th><th>协作单位</th></tr>
          </thead>
          <tbody>
            <tr v-for="(row, index) in draft" :key="index">
              <td><input v-model="row.slot" :data-testid="`draft-slot-${index}`" required /></td>
              <td><input v-model="row.start" :data-testid="`draft-start-${index}`" required /></td>
              <td><input v-model="row.end" :data-testid="`draft-end-${index}`" required /></td>
              <td><input v-model="row.person" :data-testid="`draft-person-${index}`" required /></td>
              <td>
                <select v-model.number="row.unit_id" :data-testid="`draft-unit-${index}`">
                  <option v-for="unit in units" :key="unit.unit_id" :value="unit.unit_id">
                    {{ unit.unit_name }}
                  </option>
                </select>
              </td>
            </tr>
          </tbody>
        </table>
        <div class="page-actions">
          <button class="btn" type="button" @click="addDraft">增加班次</button>
          <button class="btn" type="button" @click="showDispatch = false">取消</button>
          <button class="btn primary" data-testid="submit-dispatch" type="submit" :disabled="submitting">
            {{ submitting ? '送审中…' : submitLabel }}
          </button>
        </div>
      </form>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  acceptShift,
  listDispatchUnits,
  listEntries,
  loadUnitDesk,
  loadVoyagePlan,
  reapplyShift,
  releaseShift,
  resubmitShiftBatch,
  restoreShift,
  submitShiftBatch,
} from '@/api/backend-service'
import type {
  DispatchShift,
  ShiftSpecPayload,
  UnitDesk,
  UnitQuota,
  VoyagePlan,
} from '@/api/backend-service'
import type { EntryRow } from '@/data/types'

const voyages = ref<EntryRow[]>([])
const units = ref<UnitQuota[]>([])
const voyageId = ref<number>(0)
const deskUnitId = ref<number>(0)
const plan = ref<VoyagePlan | null>(null)
const desk = ref<UnitDesk | null>(null)
const message = ref('')
const isError = ref(false)
const showDispatch = ref(false)
const submitting = ref(false)

type DraftShift = ShiftSpecPayload
const draft = ref<DraftShift[]>([])

const selectedVoyage = computed(() =>
  voyages.value.find((voyage) => voyage.id === voyageId.value) ?? null,
)
const submitLabel = computed(() => (plan.value?.batch ? '重发该批' : '送审该批'))

function statusClass(status: string) {
  if (status === '已受理') return 'tag-ok'
  if (status === '冲突') return 'tag-danger'
  if (status === '已释放') return 'tag-warn'
  return 'tag-muted'
}

function notify(text: string, error = false) {
  message.value = text
  isError.value = error
}

async function reload() {
  if (!voyageId.value) return
  try {
    plan.value = await loadVoyagePlan(voyageId.value)
  } catch (error) {
    notify(error instanceof Error ? error.message : '航次作业安排读取失败', true)
  }
}

async function reloadDesk() {
  if (!deskUnitId.value) return
  try {
    desk.value = await loadUnitDesk(deskUnitId.value)
  } catch (error) {
    notify(error instanceof Error ? error.message : '协作台读取失败', true)
  }
}

async function reloadUnits() {
  units.value = await listDispatchUnits()
  if (!deskUnitId.value && units.value.length) {
    deskUnitId.value = units.value[0].unit_id
  }
}

function openDispatch() {
  message.value = ''
  const existing = plan.value?.batch?.shifts ?? []
  draft.value = existing.length
    ? existing.map((shift) => ({
        slot: shift.slot,
        start: shift.start,
        end: shift.end,
        person: shift.responsible_person,
        unit_id: shift.unit_id,
      }))
    : [{ slot: '06:00', start: '06:00', end: '08:00', person: '', unit_id: units.value[0]?.unit_id ?? 1 }]
  showDispatch.value = true
}

function addDraft() {
  const last = draft.value[draft.value.length - 1]
  draft.value.push({
    slot: '',
    start: last?.end ?? '',
    end: '',
    person: '',
    unit_id: last?.unit_id ?? units.value[0]?.unit_id ?? 1,
  })
}

async function submitDispatch() {
  submitting.value = true
  message.value = ''
  try {
    const batch = plan.value?.batch
    const result = batch
      ? await resubmitShiftBatch(batch.id, draft.value, batch.leader)
      : await submitShiftBatch(voyageId.value, draft.value)
    notify(result.message, !result.ok)
    if (result.ok) {
      showDispatch.value = false
      await Promise.all([reload(), reloadUnits(), reloadDesk()])
    }
  } catch (error) {
    notify(error instanceof Error ? error.message : '送审失败', true)
  } finally {
    submitting.value = false
  }
}

async function handleAccept(shift: DispatchShift) {
  const result = await acceptShift(shift.id, deskUnitId.value)
  notify(result.message, !result.ok)
  await Promise.all([reload(), reloadUnits(), reloadDesk()])
}

async function handleRelease(shift: DispatchShift) {
  const result = await releaseShift(shift.id, deskUnitId.value, '协作台主动释放')
  notify(result.message, !result.ok)
  await Promise.all([reload(), reloadUnits(), reloadDesk()])
}

async function handleRestore(shift: DispatchShift) {
  const result = await restoreShift(shift.id, deskUnitId.value)
  notify(result.message, !result.ok)
  await Promise.all([reload(), reloadUnits(), reloadDesk()])
}

async function handleReapply(shift: DispatchShift) {
  const person = window.prompt('新的作业负责人', shift.responsible_person) ?? ''
  if (!person) return
  const result = await reapplyShift(shift.id, person, '班长重新申请')
  notify(result.message, !result.ok)
  await Promise.all([reload(), reloadUnits(), reloadDesk()])
}

onMounted(async () => {
  try {
    const payload = await listEntries('research_voyage', {})
    voyages.value = payload.items
    if (voyages.value.length) voyageId.value = voyages.value[0].id
    await reloadUnits()
    await Promise.all([reload(), reloadDesk()])
  } catch (error) {
    notify(error instanceof Error ? error.message : '派班数据读取失败', true)
  }
})
</script>
