<template>
  <section class="recon-panel" data-testid="fuel-recon-panel">
    <h3 class="recon-title">供应商油账对账</h3>
    <p class="recon-desc">
      按票导入供应商油账文件（CSV：行号,燃料类型,数量,单位,供应商单价,燃料记录编号），
      系统对照费率核算的已审定费率逐行算出差额；可报账行关联原油单提交过账请求，
      费率未审定或单位待换算的行保持待核。同一油账重复上传不会二次形成差额。
    </p>

    <form class="recon-import" data-testid="recon-import-form" @submit.prevent="submitImport">
      <label>
        <span>票号</span>
        <input v-model="ticket" data-testid="recon-ticket" placeholder="如 OIL-2026-0001" required />
      </label>
      <label>
        <span>供应商</span>
        <input v-model="supplier" data-testid="recon-supplier" placeholder="供应商名称" required />
      </label>
      <label>
        <span>油账文件</span>
        <input type="file" accept=".csv,text/csv,text/plain" data-testid="recon-file" @change="readFile" />
      </label>
      <label class="recon-content">
        <span>文件内容（CSV）</span>
        <textarea v-model="content" rows="4" data-testid="recon-content" required></textarea>
      </label>
      <div class="recon-import-actions">
        <button class="btn ghost" type="button" data-testid="recon-fill-sample" @click="fillSample">
          填入示例油账
        </button>
        <button class="btn primary" type="submit" data-testid="recon-import" :disabled="importing">
          {{ importing ? '导入中…' : '按票导入对账' }}
        </button>
      </div>
    </form>

    <div v-if="batches.length" class="recon-batches">
      <div class="recon-batch-bar">
        <label>
          <span>油账批次</span>
          <select v-model="selectedId" data-testid="recon-batch-select">
            <option v-for="batch in batches" :key="batch.id" :value="batch.id">
              {{ batch.票号 }}（{{ batch.供应商 }} · {{ batch.状态 }}）
            </option>
          </select>
        </label>
        <div class="recon-batch-actions">
          <button class="btn" type="button" data-testid="recon-export-all" @click="exportDiff(false)">
            下载差额清单
          </button>
          <button class="btn" type="button" data-testid="recon-export-reportable" @click="exportDiff(true)">
            下载可报账差额单
          </button>
        </div>
      </div>

      <table v-if="current" class="data-table" data-testid="recon-line-table">
        <thead>
          <tr>
            <th>行号</th>
            <th>燃料类型</th>
            <th>数量</th>
            <th>单位</th>
            <th>供应商单价</th>
            <th>核准单价</th>
            <th>差额</th>
            <th>原油单</th>
            <th>状态</th>
            <th>待核原因</th>
            <th>可执行动作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="line in current.lines" :key="line.id" :data-testid="`recon-line-${line.行号}`">
            <td>{{ line.行号 }}</td>
            <td>{{ line.燃料类型 }}</td>
            <td>{{ line.数量 }}</td>
            <td>{{ line.单位 }}</td>
            <td>{{ line.供应商单价 }}</td>
            <td>{{ line.核准单价 === '' ? '—' : line.核准单价 }}</td>
            <td>{{ line.差额 === '' ? '—' : line.差额 }}</td>
            <td>{{ line.燃料记录编号 }}</td>
            <td>{{ line.状态 }}</td>
            <td>{{ line.待核原因 || '—' }}</td>
            <td class="row-actions">
              <button
                v-if="line.状态 === '可报账'"
                class="link"
                type="button"
                :data-testid="`recon-settle-${line.行号}`"
                @click="settle(line)"
              >
                报账过账
              </button>
              <button
                v-if="line.状态 === '待核'"
                class="link"
                type="button"
                :data-testid="`recon-return-${line.行号}`"
                @click="returnRate(line)"
              >
                退回费率
              </button>
              <button
                v-if="line.状态 === '待核' || line.状态 === '费率退回'"
                class="link"
                type="button"
                :data-testid="`recon-correct-${line.行号}`"
                @click="openCorrect(line)"
              >
                更正续办
              </button>
            </td>
          </tr>
        </tbody>
      </table>

      <div v-if="correcting" class="recon-correct" data-testid="recon-correct-form">
        <p>
          更正第 {{ correcting.行号 }} 行（{{ correcting.燃料类型 }}）：
          补录迟到的单位换算，已核准数值须按实际单位录入；留空表示沿用油账原值。
        </p>
        <label>
          <span>更正数量</span>
          <input v-model="correctQty" data-testid="correct-quantity" placeholder="如 1.5" />
        </label>
        <label>
          <span>更正单位</span>
          <input v-model="correctUnit" data-testid="correct-unit" placeholder="如 吨" />
        </label>
        <label>
          <span>更正供应商单价</span>
          <input v-model="correctPrice" data-testid="correct-price" placeholder="如 4800" />
        </label>
        <div class="recon-import-actions">
          <button class="btn ghost" type="button" @click="correcting = null">取消</button>
          <button class="btn primary" type="button" data-testid="correct-submit" @click="submitCorrect">
            沿原油账继续办理
          </button>
        </div>
      </div>

      <div v-if="current && current.postings.length" class="recon-postings">
        <h4>过账请求</h4>
        <p v-for="posting in current.postings" :key="posting.id" class="recon-posting-item">
          第{{ posting.行号 }}行 · 差额 {{ posting.差额 }} 元 · 原油单 {{ posting.燃料记录编号 }} ·
          {{ posting.状态 }} · {{ posting.提交时间 }}
        </p>
      </div>
    </div>

    <p v-if="message" class="recon-message" :class="{ error: messageIsError }" data-testid="recon-message">
      {{ message }}
    </p>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  RECON_SAMPLE,
  downloadDifferenceList,
  importReconFile,
  listReconBatches,
  runReconLineAction,
} from '@/domain/fuel_log'
import type { ReconBatch, ReconLine } from '@/domain/fuel_log'

const emit = defineEmits<{ changed: [] }>()

const ticket = ref('')
const supplier = ref('')
const content = ref('')
const importing = ref(false)
const batches = ref<ReconBatch[]>([])
const selectedId = ref<number | null>(null)
const message = ref('')
const messageIsError = ref(false)
const correcting = ref<ReconLine | null>(null)
const correctQty = ref('')
const correctUnit = ref('')
const correctPrice = ref('')

const current = computed(
  () => batches.value.find((batch) => batch.id === selectedId.value) ?? null,
)

function notify(text: string, isError: boolean) {
  message.value = text
  messageIsError.value = isError
}

function fillSample() {
  ticket.value = RECON_SAMPLE.ticket
  supplier.value = RECON_SAMPLE.supplier
  content.value = RECON_SAMPLE.content
}

function readFile(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  const reader = new FileReader()
  reader.onload = () => {
    content.value = String(reader.result ?? '')
  }
  reader.readAsText(file)
}

async function refresh(keepSelection = true) {
  batches.value = await listReconBatches()
  if (!batches.value.length) {
    selectedId.value = null
    return
  }
  if (!keepSelection || !batches.value.some((batch) => batch.id === selectedId.value)) {
    selectedId.value = batches.value[batches.value.length - 1].id
  }
}

async function submitImport() {
  importing.value = true
  try {
    const result = await importReconFile(ticket.value, supplier.value, content.value)
    notify(result.message, !result.ok)
    await refresh(false)
    if (result.batch) selectedId.value = result.batch.id
    emit('changed')
  } catch (error) {
    notify(error instanceof Error ? error.message : '油账导入失败', true)
  } finally {
    importing.value = false
  }
}

async function applyResult(result: { ok: boolean; message: string }) {
  notify(result.message, !result.ok)
  await refresh()
  emit('changed')
}

async function settle(line: ReconLine) {
  try {
    await applyResult(await runReconLineAction(line.id, '报账过账'))
  } catch (error) {
    notify(error instanceof Error ? error.message : '报账过账失败', true)
  }
}

async function returnRate(line: ReconLine) {
  try {
    await applyResult(await runReconLineAction(line.id, '退回费率'))
  } catch (error) {
    notify(error instanceof Error ? error.message : '退回费率失败', true)
  }
}

function openCorrect(line: ReconLine) {
  correcting.value = line
  correctQty.value = ''
  correctUnit.value = ''
  correctPrice.value = ''
}

async function submitCorrect() {
  if (!correcting.value) return
  const corrections: { quantity?: number; unit?: string; unit_price?: number } = {}
  if (correctQty.value.trim()) corrections.quantity = Number(correctQty.value)
  if (correctUnit.value.trim()) corrections.unit = correctUnit.value.trim()
  if (correctPrice.value.trim()) corrections.unit_price = Number(correctPrice.value)
  try {
    const result = await runReconLineAction(correcting.value.id, '更正续办', corrections)
    correcting.value = null
    await applyResult(result)
  } catch (error) {
    notify(error instanceof Error ? error.message : '更正续办失败', true)
  }
}

async function exportDiff(onlyReportable: boolean) {
  if (!current.value) return
  try {
    await downloadDifferenceList(current.value.id, onlyReportable)
  } catch (error) {
    notify(error instanceof Error ? error.message : '差额清单下载失败', true)
  }
}

onMounted(async () => {
  try {
    await refresh()
  } catch {
    // 后端未就绪时面板静默，主列表错误由工作台提示
  }
})
</script>

<style scoped>
.recon-panel {
  margin-top: 16px;
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 14px 16px;
}
.recon-title {
  margin: 0 0 6px;
  font-size: 15px;
}
.recon-desc {
  margin: 0 0 12px;
  color: var(--muted);
  font-size: 12px;
}
.recon-import {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: flex-end;
  margin-bottom: 12px;
}
.recon-import label,
.recon-correct label,
.recon-batch-bar label {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--muted);
}
.recon-import input,
.recon-import textarea,
.recon-correct input,
.recon-batch-bar select {
  padding: 6px 10px;
  border: 1px solid var(--border);
  border-radius: 6px;
  font-size: 13px;
}
.recon-content {
  flex: 1 1 100%;
}
.recon-content textarea {
  width: 100%;
  font-family: monospace;
}
.recon-import-actions {
  display: flex;
  gap: 8px;
}
.recon-batch-bar {
  display: flex;
  justify-content: space-between;
  align-items: flex-end;
  gap: 10px;
  margin-bottom: 8px;
}
.recon-batch-actions {
  display: flex;
  gap: 8px;
}
.recon-correct {
  margin-top: 10px;
  padding: 10px 12px;
  border: 1px dashed var(--border);
  border-radius: 8px;
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: flex-end;
}
.recon-correct p {
  flex: 1 1 100%;
  margin: 0;
  font-size: 12px;
  color: var(--muted);
}
.recon-postings {
  margin-top: 10px;
}
.recon-postings h4 {
  margin: 0 0 6px;
  font-size: 13px;
}
.recon-posting-item {
  margin: 2px 0;
  font-size: 12px;
  color: var(--muted);
}
.recon-message {
  margin: 10px 0 0;
  font-size: 13px;
  color: #027a48;
}
.recon-message.error {
  color: #b42318;
}
</style>
