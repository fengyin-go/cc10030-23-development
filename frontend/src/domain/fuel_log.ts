/** 燃料记录领域差异：供应商油账按票导入对账、差额清单与报账过账。 */
import { request } from '@/api/client'

export type ReconLine = {
  id: number
  batch_id: number
  票号: string
  行号: string
  燃料类型: string
  数量: number
  单位: string
  供应商单价: number
  燃料记录编号: number
  核准单价: number | ''
  差额: number | ''
  状态: string
  待核原因: string
}

export type ReconPosting = {
  id: number
  票号: string
  行号: string
  燃料记录编号: number
  差额: number
  状态: string
  提交时间: string
}

export type ReconBatch = {
  id: number
  票号: string
  供应商: string
  文件名: string
  导入时间: string
  状态: string
  lines: ReconLine[]
  postings: ReconPosting[]
}

export type ReconResult = {
  ok: boolean
  message: string
  batch?: ReconBatch
  line?: ReconLine
}

/** 供应商油账文件列：行号,燃料类型,数量,单位,供应商单价,燃料记录编号 */
export const RECON_SAMPLE = {
  ticket: 'OIL-2026-0001',
  supplier: '远洋燃料供应公司',
  content: `行号,燃料类型,数量,单位,供应商单价,燃料记录编号
A,柴油,2,吨,5002,4
B,低硫油,10,桶,720,5
`,
}

export async function importReconFile(
  ticket: string,
  supplier: string,
  content: string,
  filename = '',
): Promise<ReconResult> {
  const response = await request('/api/fuel_log/recon/import', {
    method: 'POST',
    body: JSON.stringify({ ticket, supplier, content, filename }),
  })
  return (await response.json()) as ReconResult
}

export async function listReconBatches(): Promise<ReconBatch[]> {
  const response = await request('/api/fuel_log/recon/batches')
  if (!response.ok) throw new Error('油账批次读取失败')
  const payload = (await response.json()) as { items: ReconBatch[] }
  return payload.items
}

export async function runReconLineAction(
  lineId: number,
  action: string,
  corrections: { quantity?: number; unit?: string; unit_price?: number } = {},
): Promise<ReconResult> {
  const response = await request(`/api/fuel_log/recon/lines/${lineId}/actions`, {
    method: 'POST',
    body: JSON.stringify({ action, ...corrections }),
  })
  return (await response.json()) as ReconResult
}

/** 下载差额清单；onlyReportable 时即为港代提交结算用的可报账差额单。 */
export async function downloadDifferenceList(
  batchId: number,
  onlyReportable = false,
): Promise<void> {
  const query = onlyReportable ? `?status=${encodeURIComponent('可报账')}` : ''
  const response = await request(`/api/fuel_log/recon/batches/${batchId}/differences/export${query}`)
  if (!response.ok) throw new Error('差额清单下载失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = onlyReportable
    ? `fuel_recon_reportable_${batchId}.csv`
    : `fuel_recon_diff_${batchId}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}
