<template>
  <el-card shadow="never" class="page-card">
    <template #header>
      <div class="card-head">
        <div>
          <div class="card-title">域名检测</div>
          <div class="card-sub">
            输入一个域名，检测可注册性、合规风险与历史使用痕迹；不做生成，检测源与「域名生成检测」一致
          </div>
        </div>
      </div>
    </template>

    <el-form :model="form" label-width="72px" @submit.prevent="onCheck">
      <el-form-item label="域名">
        <el-input
          v-model="form.domain"
          placeholder="例如：xvoma.com（不填后缀默认按 .com 处理）"
          clearable
          :disabled="running"
          class="domain-input"
          @keyup.enter="onCheck"
        />
      </el-form-item>
      <el-form-item>
        <el-button type="primary" :loading="running" @click="onCheck">
          {{ running ? '检测中...' : '开始检测' }}
        </el-button>
        <el-button v-if="running" type="danger" plain @click="onAbort">取消检测</el-button>
      </el-form-item>
    </el-form>

    <el-alert
      v-if="progressText"
      :title="progressText"
      type="info"
      :closable="false"
      show-icon
      class="progress-alert"
    />

    <el-divider v-if="rows.length > 0" />

    <DomainTable
      v-if="rows.length > 0"
      :domains="rows"
      :checking="checking"
      :compliance-checking="complianceChecking"
      :history-checking="historyChecking"
      hide-reason
    />

    <el-empty
      v-if="!running && rows.length === 0 && checkedOnce"
      description="没有检测结果"
    />
    <el-empty
      v-else-if="!running && rows.length === 0"
      description="输入一个域名后点击「开始检测」"
    />
  </el-card>
</template>

<script setup>
import { ref } from 'vue'
import { ElMessage } from 'element-plus'
import DomainTable from './DomainTable.vue'
import { checkCompliance, checkDomains, checkHistorySource } from '../api'
import { cloneJson, createRecordSaver, newClientId } from '../searchRecord'

// 与 App.vue（域名生成检测）保持一致：三个主源并行，VirusTotal 仅在主源都没命中时再查
const PRIMARY_HISTORY_SOURCES = ['wayback', 'trustpilot', 'gridinsoft']

// 一次手动检测也存一条「我的记录」（与生成流程共用同一个保存模块）
const saveRecordSnapshot = createRecordSaver({ successMessage: '已保存到「我的记录」' })

// 手动输入的域名没有生成理由，用它填 reason 字段，详情里不会是空白
const MANUAL_REASON = '手动输入的域名'

const form = ref({ domain: '' })
const rows = ref([])
const running = ref(false)
const checking = ref(false)
const complianceChecking = ref(false)
const historyChecking = ref(false)
const progressText = ref('')
const checkedOnce = ref(false)
let controller = null

/**
 * 规范化用户输入：去协议/路径/查询串、转小写、去尾部点，无后缀补 .com。
 * @returns {string} 规范化后的域名；空串表示未填；null 表示含非法字符
 */
function normalizeDomain(raw) {
  let s = String(raw || '').trim().toLowerCase()
  if (!s) return ''
  s = s.replace(/^[a-z]+:\/\//, '') // http:// https:// 等
  s = s.split(/[/?#]/)[0].trim() // 去掉路径/查询串/锚点
  s = s.replace(/^\.+/, '').replace(/\.+$/, '')
  if (!s) return ''
  if (!/^[a-z0-9.-]+$/.test(s)) return null
  if (!s.includes('.')) s += '.com'
  return s
}

// 根据已合并的 sources 重算汇总结论（与后端 archive._summarize 语义一致）
function recomputeHistorySummary(sources) {
  const vals = Object.values(sources || {}).filter(Boolean)
  const asked = vals.filter((s) => s.status === 'ok')
  const errored = vals.filter((s) => s.status === 'error')
  let ever_used
  if (asked.some((s) => s.hit === true)) ever_used = true
  else if (errored.length > 0) ever_used = null
  else if (asked.length > 0 && asked.every((s) => s.hit === false)) ever_used = false
  else ever_used = null
  let history_status
  if (vals.length === 0) history_status = null
  else if (errored.length === 0) history_status = 'ok'
  else if (errored.length === vals.length) history_status = 'error'
  else history_status = 'partial'
  return {
    ever_used,
    history_status,
    source_count: vals.filter((s) => s.hit === true).length,
    ok_count: asked.length,
  }
}

/** 合并某个源的返回（单域名），并重算汇总 */
function mergeSource(domain, patch) {
  rows.value = rows.value.map((r) => {
    if (r.domain !== domain) return r
    const merged = { ...(r.sources || {}), ...patch }
    return { ...r, sources: merged, ...recomputeHistorySummary(merged) }
  })
}

function markSourceFailed(domain, source, msg) {
  mergeSource(domain, {
    [source]: { source, status: 'error', hit: null, message: '检测失败', detail: msg },
  })
}

async function onCheck() {
  if (running.value) return

  const name = normalizeDomain(form.value.domain)
  if (name === '') {
    ElMessage.warning('请先输入要检测的域名')
    return
  }
  if (name === null) {
    ElMessage.warning('域名格式不正确，只能包含字母、数字、点和连字符')
    return
  }

  if (controller) controller.abort()
  controller = new AbortController()
  const myController = controller
  const signal = myController.signal

  running.value = true
  checkedOnce.value = true
  checking.value = false
  complianceChecking.value = false
  historyChecking.value = false
  progressText.value = ''
  form.value.domain = name

  // 先放一行占位，表格立刻可见（与生成流程一致：未检测项显示「检测中」）
  rows.value = [{ domain: name, reason: MANUAL_REASON, registrable: null, sources: {} }]

  // 一条记录 = 一次检测；主题就用被检测的域名，描述标明来源
  const record = {
    clientId: newClientId(),
    theme: name,
    description: '手动域名检测',
    status: 'completed',
    error: '',
    rounds: 1,
    domains: [],
    saved: false,
  }

  try {
    // 1) 可注册性（Cloudflare）
    checking.value = true
    progressText.value = '正在检测域名可注册性（Cloudflare）...'
    const domainResult = await checkDomains([name], signal)
    if (!domainResult.success) {
      throw new Error(domainResult.message || '可注册性检测失败')
    }
    const info = (domainResult.data || [])[0] || null
    rows.value = rows.value.map((r) => ({
      ...r,
      registrable: info ? info.registrable : null,
      checkReason: info ? info.reason : '',
      pricing: info ? info.pricing : null,
    }))
    checking.value = false
    progressText.value = ''

    if (!info || info.registrable !== true) {
      ElMessage.warning(
        info && info.registrable === false
          ? `${name} 已被注册，跳过合规与历史痕迹检测`
          : `${name} 可注册状态未知，跳过合规与历史痕迹检测`
      )
      return
    }
    ElMessage.success(`${name} 可注册，继续检测合规与历史痕迹`)

    // 2) 合规风险（GPT）
    complianceChecking.value = true
    progressText.value = '正在检测合规风险...'
    try {
      const compliance = await checkCompliance([{ domain: name, reason: MANUAL_REASON }], signal)
      if (compliance.success) {
        const risk = (compliance.data || [])[0]
        if (risk) {
          rows.value = rows.value.map((r) =>
            r.domain === name
              ? {
                  ...r,
                  risk_level: risk.risk_level,
                  target_brand: risk.target_brand,
                  risk_reason: risk.risk_reason,
                  negative_review: risk.negative_review,
                }
              : r
          )
        }
      } else {
        ElMessage.warning('合规检测失败：' + (compliance.message || '未知错误'))
        rows.value = rows.value.map((r) =>
          r.domain === name
            ? { ...r, risk_level: '未知', risk_reason: '检测失败 - ' + (compliance.message || '批量请求异常') }
            : r
        )
      }
    } catch (e) {
      if (e.name === 'AbortError' || e.code === 'ERR_CANCELED') throw e
      console.error('[domain-check] 合规检测失败：', e)
      ElMessage.error('合规检测请求失败：' + (e.message || '未知错误'))
      rows.value = rows.value.map((r) =>
        r.domain === name ? { ...r, risk_level: '未知', risk_reason: '检测失败 - 网络异常' } : r
      )
    } finally {
      complianceChecking.value = false
      progressText.value = ''
    }

    // 3) 历史痕迹：主源并行，每源一个独立请求
    historyChecking.value = true
    progressText.value = '历史使用痕迹检测中（各源独立返回，请稍候）...'
    try {
      await Promise.all(
        PRIMARY_HISTORY_SOURCES.map(async (src) => {
          try {
            const result = await checkHistorySource([name], src, signal)
            if (result && result.success && Array.isArray(result.data)) {
              mergeSource(name, (result.data[0] && result.data[0].sources) || {})
            } else {
              markSourceFailed(name, src, (result && result.message) || '检测失败')
            }
          } catch (e) {
            if (e.name === 'AbortError' || e.code === 'ERR_CANCELED') throw e
            console.error(`[domain-check] ${src} 请求失败：`, e)
            markSourceFailed(name, src, '请求失败 - ' + (e.message || '网络异常'))
          }
        })
      )

      // VirusTotal：仅当其他源都没命中时才查（省免费额度），与生成流程规则一致
      const hitByOther = Object.entries(rows.value[0]?.sources || {}).some(
        ([key, s]) => key !== 'virustotal' && s && s.status === 'ok' && s.hit === true
      )
      if (hitByOther) {
        mergeSource(name, {
          virustotal: {
            source: 'virustotal',
            label: 'VirusTotal',
            status: 'skipped',
            hit: null,
            count: 0,
            message: '已跳过',
            detail: '已有其他源确认曾被使用，无需再查（省额度）',
          },
        })
      } else {
        progressText.value = 'VirusTotal 查询中（免费额度约 15 秒/域名）...'
        try {
          const result = await checkHistorySource([name], 'virustotal', signal)
          if (result && result.success && Array.isArray(result.data)) {
            mergeSource(name, (result.data[0] && result.data[0].sources) || {})
          } else {
            markSourceFailed(name, 'virustotal', (result && result.message) || '检测失败')
          }
        } catch (e) {
          if (e.name === 'AbortError' || e.code === 'ERR_CANCELED') throw e
          console.error('[domain-check] virustotal 请求失败：', e)
          markSourceFailed(name, 'virustotal', '请求失败 - ' + (e.message || '网络异常'))
        }
      }

      const row = rows.value[0] || {}
      if (row.ever_used === true) {
        ElMessage.warning('检测完成：该域名曾被使用过')
      } else if (row.ever_used === false) {
        ElMessage.success('检测完成：未发现历史使用痕迹')
      } else {
        ElMessage.info('检测完成：部分痕迹源失败，结论可能不完整')
      }
    } finally {
      historyChecking.value = false
      progressText.value = ''
    }
  } catch (e) {
    if (e.name === 'AbortError' || e.code === 'ERR_CANCELED') {
      record.status = 'interrupted'
      record.error = '用户取消检测'
      ElMessage.warning('已取消检测')
    } else {
      record.status = 'failed'
      record.error = e.message || '未知错误'
      console.error('[domain-check] 检测失败：', e)
      ElMessage.error('检测失败：' + (e.message || '未知错误'))
    }
  } finally {
    if (controller === myController) {
      running.value = false
      checking.value = false
      complianceChecking.value = false
      historyChecking.value = false
      progressText.value = ''
      controller = null
    }
    // 无论完成、失败还是取消，都把这次检测存进「我的记录」
    record.domains = cloneJson(rows.value)
    await saveRecordSnapshot(record)
  }
}

function onAbort() {
  if (controller) controller.abort()
}
</script>

<style scoped>
.page-card {
  min-height: calc(100vh - 104px);
}

.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.card-title {
  font-size: 16px;
  font-weight: 600;
  color: #303133;
}

.card-sub {
  margin-top: 4px;
  font-size: 12px;
  color: #909399;
}

.domain-input {
  max-width: 420px;
}

.progress-alert {
  margin-top: 8px;
}
</style>
