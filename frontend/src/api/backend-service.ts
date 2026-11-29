import { request } from './client'
import { moduleMeta } from '@/data/modules'
import type { ActionResult, EntryRow, OverviewResult, PageResult } from '@/data/types'

export { moduleMeta }

export async function listEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<PageResult> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}?${query}`)
  if (!response.ok) throw new Error('业务数据读取失败')
  return await response.json()
}

export async function createEntry(
  key: string,
  values: Record<string, string>,
): Promise<ActionResult> {
  const response = await request(`/api/${key}`, {
    method: 'POST',
    body: JSON.stringify({ values }),
  })
  return await response.json()
}

export async function runAction(
  key: string,
  id: number,
  action: string,
): Promise<ActionResult> {
  const response = await request(`/api/${key}/${id}/actions`, {
    method: 'POST',
    body: JSON.stringify({ action }),
  })
  return await response.json()
}

export async function downloadEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<void> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}/export?${query}`)
  if (!response.ok) throw new Error('业务数据导出失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${key}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}

export async function loadOverview(): Promise<OverviewResult> {
  const response = await request('/api/overview')
  if (!response.ok) throw new Error('运营概览读取失败')
  return await response.json()
}

// ---------------------------------------------------------------------------
// 航次批量派班 / 协作台接单
// ---------------------------------------------------------------------------
export type DispatchShift = {
  id: number
  batch_id: number
  voyage_id: number
  slot: string
  start: string
  end: string
  person: string
  responsible_person: string
  unit_id: number
  unit_name: string
  status: string
  receipt_no: string
  accepted_by: string
  accepted_at: string
  released_by: string
  released_at: string
  release_reason: string
  quota_charged: boolean
  conflict_reason: string
  can_accept: boolean
  accept_block_reason: string
  can_take_task: boolean
  task_status: string
  reapply_required: boolean
  reapply_hint: string
  withdrawn: boolean
}

export type DispatchBatch = {
  id: number
  voyage_id: number
  voyage_no: string
  leader: string
  revision: number
  current: boolean
  status: string
  created_at: string
  updated_at: string
  shifts: DispatchShift[]
  active_shift_count: number
  accepted_count: number
  pending_count: number
  conflict_count: number
}

export type VoyagePlan = {
  voyage_id: number
  voyage_no: string
  voyage: EntryRow | null
  batch: DispatchBatch | null
  shifts: DispatchShift[]
  accepted_count: number
  missing_count: number
  summary: string
}

export type UnitQuota = {
  unit_id: number
  unit_name: string
  unit_status: string
  quota_total: number
  quota_used: number
  quota_available: number
}

export type UnitDesk = {
  unit: UnitQuota
  quota: UnitQuota
  shifts: DispatchShift[]
  receipts: DispatchShift[]
  can_accept_count: number
  accepted_count: number
}

export type ShiftSpecPayload = {
  slot: string
  start: string
  end: string
  person: string
  unit_id: number
  remark?: string
}

export async function loadVoyagePlan(voyageId: number): Promise<VoyagePlan> {
  const response = await request(`/api/voyage-dispatch/voyages/${voyageId}`)
  if (!response.ok) throw new Error('航次作业安排读取失败')
  return await response.json()
}

export async function listDispatchUnits(): Promise<UnitQuota[]> {
  const response = await request('/api/voyage-dispatch/units')
  if (!response.ok) throw new Error('协作单位名额读取失败')
  return (await response.json()).items
}

export async function loadUnitDesk(unitId: number): Promise<UnitDesk> {
  const response = await request(`/api/voyage-dispatch/units/${unitId}/desk`)
  if (!response.ok) throw new Error('协作台读取失败')
  return await response.json()
}

export async function submitShiftBatch(
  voyageId: number,
  shifts: ShiftSpecPayload[],
  leader = '',
): Promise<ActionResult & { entry?: DispatchBatch }> {
  const response = await request(`/api/voyage-dispatch/voyages/${voyageId}/batches`, {
    method: 'POST',
    body: JSON.stringify({ shifts, leader }),
  })
  return await response.json()
}

export async function resubmitShiftBatch(
  batchId: number,
  shifts: ShiftSpecPayload[],
  leader = '',
): Promise<ActionResult & { entry?: DispatchBatch }> {
  const response = await request(`/api/voyage-dispatch/batches/${batchId}/resubmit`, {
    method: 'POST',
    body: JSON.stringify({ shifts, leader }),
  })
  return await response.json()
}

export async function acceptShift(
  shiftId: number,
  unitId: number,
): Promise<ActionResult & { entry?: DispatchShift }> {
  const response = await request(`/api/voyage-dispatch/shifts/${shiftId}/accept`, {
    method: 'POST',
    body: JSON.stringify({ unit_id: unitId }),
  })
  return await response.json()
}

export async function releaseShift(
  shiftId: number,
  unitId: number,
  reason: string,
): Promise<ActionResult & { entry?: DispatchShift }> {
  const response = await request(`/api/voyage-dispatch/shifts/${shiftId}/release`, {
    method: 'POST',
    body: JSON.stringify({ unit_id: unitId, reason }),
  })
  return await response.json()
}

export async function restoreShift(
  shiftId: number,
  unitId: number,
): Promise<ActionResult & { entry?: DispatchShift }> {
  const response = await request(`/api/voyage-dispatch/shifts/${shiftId}/restore`, {
    method: 'POST',
    body: JSON.stringify({ unit_id: unitId }),
  })
  return await response.json()
}

export async function reapplyShift(
  shiftId: number,
  person: string,
  reason: string,
): Promise<ActionResult & { entry?: DispatchShift }> {
  const response = await request(`/api/voyage-dispatch/shifts/${shiftId}/reapply`, {
    method: 'POST',
    body: JSON.stringify({ person, reason }),
  })
  return await response.json()
}
