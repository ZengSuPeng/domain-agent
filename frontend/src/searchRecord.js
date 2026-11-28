/**
 * 「我的记录」保存逻辑（生成页与手动检测页共用）。
 *
 * 一条记录 = 一次生成搜索或一次手动域名检测。这里统一处理：
 *   - client_id 幂等（同一用户 + 同一 client_id 不会重复插入）
 *   - 数据库未配置（503）时只提示一次，不反复打扰
 *   - 保存成功后派发 records:changed，让「我的记录」页自动刷新
 */
import { ElMessage } from 'element-plus'
import { saveSearchRecord } from './api'

// 503（未配 DATABASE_URL）提示只弹一次
let warningShown = false

export function newClientId() {
  if (globalThis.crypto?.randomUUID) return crypto.randomUUID()
  return `${Date.now()}-${Math.random().toString(36).slice(2, 10)}`
}

/** 深拷贝域名快照：记录里存的是当时的结果，后续表格变化不影响已存内容 */
export function cloneJson(value) {
  try {
    return JSON.parse(JSON.stringify(value || []))
  } catch {
    return []
  }
}

function warnRecordSave(message, status) {
  console.warn('保存搜索记录失败：', message)
  if (status === 503) {
    if (warningShown) return
    warningShown = true
    ElMessage.warning('「我的记录」未启用：后端还没有配置 DATABASE_URL')
    return
  }
  ElMessage.warning('记录保存失败：' + message)
}

/**
 * 生成一个保存函数。
 * @param {Object} options
 * @param {() => boolean} [options.enabled] 返回 false 时跳过保存（例如登录已失效）
 * @param {string} [options.successMessage] 自定义成功提示
 */
export function createRecordSaver({ enabled = () => true, successMessage = '' } = {}) {
  return async function saveRecordSnapshot(record) {
    if (!record || record.saved || !enabled()) return
    record.saved = true
    try {
      const res = await saveSearchRecord({
        client_id: record.clientId,
        theme: record.theme,
        description: record.description,
        status: record.status,
        error_message: record.error,
        rounds: record.rounds,
        domains: record.domains,
      })
      if (res?.success) {
        if (record.status !== 'failed') {
          ElMessage.success(
            successMessage ||
              (record.status === 'interrupted'
                ? '已保存中断记录到「我的记录」'
                : '已保存到「我的记录」')
          )
        }
        window.dispatchEvent(new CustomEvent('records:changed'))
      } else {
        warnRecordSave(res?.message || '未知错误')
      }
    } catch (e) {
      warnRecordSave(
        e?.response?.data?.message || e?.message || '网络异常',
        e?.response?.status
      )
    }
  }
}
