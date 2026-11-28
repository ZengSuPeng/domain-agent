<template>
  <el-card shadow="never" class="records-page">
    <template #header>
      <div class="records-header">
        <div>
          <div class="records-title">我的记录</div>
          <div class="records-sub">每次生成检测都会自动保存，只有你自己能看到</div>
        </div>
        <el-button size="small" :loading="loading" @click="load">刷新</el-button>
      </div>
    </template>

    <el-alert
      v-if="error"
      class="records-alert"
      :title="error"
      type="error"
      :closable="false"
      show-icon
    />

    <el-table
      v-loading="loading"
      :data="items"
      border
      stripe
      class="records-table"
      empty-text="还没有搜索记录"
    >
      <el-table-column label="时间" width="150" align="center">
        <template #default="{ row }">{{ formatTime(row.created_at) }}</template>
      </el-table-column>
      <el-table-column prop="theme" label="主题" min-width="120" show-overflow-tooltip />
      <el-table-column prop="description" label="风格描述" min-width="180" show-overflow-tooltip>
        <template #default="{ row }">{{ row.description || '—' }}</template>
      </el-table-column>
      <el-table-column label="域名" width="76" align="center">
        <template #default="{ row }">{{ row.summary?.total ?? 0 }}</template>
      </el-table-column>
      <el-table-column label="可注册" width="80" align="center">
        <template #default="{ row }">{{ row.summary?.registrable ?? 0 }}</template>
      </el-table-column>
      <el-table-column label="高风险" width="80" align="center">
        <template #default="{ row }">
          <span :class="{ 'danger-text': (row.summary?.high_risk ?? 0) > 0 }">
            {{ row.summary?.high_risk ?? 0 }}
          </span>
        </template>
      </el-table-column>
      <el-table-column label="状态" width="100" align="center">
        <template #default="{ row }">
          <el-tag :type="statusOf(row.status).type" size="small">
            {{ statusOf(row.status).text }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="130" align="center" fixed="right">
        <template #default="{ row }">
          <el-button link type="primary" size="small" @click="openDetail(row)">查看</el-button>
          <el-button link type="danger" size="small" @click="removeRecord(row)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>

    <div v-if="total > pageSize" class="records-pager">
      <el-pagination
        layout="total, prev, pager, next"
        :total="total"
        :page-size="pageSize"
        :current-page="page"
        @current-change="onPageChange"
      />
    </div>

    <el-drawer
      v-model="detailVisible"
      size="86%"
      :title="detail?.theme || '记录详情'"
      destroy-on-close
    >
      <div v-loading="detailLoading" class="detail-wrap">
        <template v-if="detail">
          <div class="detail-meta">
            <el-tag :type="statusOf(detail.status).type" size="small">
              {{ statusOf(detail.status).text }}
            </el-tag>
            <span>{{ formatTime(detail.created_at) }}</span>
            <span>
              共 {{ detail.rounds }} 轮 · {{ detail.summary?.total ?? detail.domains.length }} 个域名
              · 可注册 {{ detail.summary?.registrable ?? 0 }}
            </span>
          </div>
          <div v-if="detail.description" class="detail-desc">{{ detail.description }}</div>
          <el-alert
            v-if="detail.error_message"
            class="detail-error"
            :title="detail.error_message"
            type="warning"
            :closable="false"
            show-icon
          />
          <DomainTable :domains="detail.domains" readonly />
        </template>
      </div>
    </el-drawer>
  </el-card>
</template>

<script setup>
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import DomainTable from './DomainTable.vue'
import { deleteSearchRecord, getSearchRecord, getSearchRecords } from '../api'

const loading = ref(false)
const error = ref('')
const items = ref([])
const total = ref(0)
const page = ref(1)

const detailVisible = ref(false)
const detailLoading = ref(false)
const detail = ref(null)

const pageSize = 20

const STATUS = {
  completed: { text: '已完成', type: 'success' },
  interrupted: { text: '已中断', type: 'warning' },
  failed: { text: '失败', type: 'danger' },
}

function statusOf(status) {
  return STATUS[status] || { text: status || '未知', type: 'info' }
}

const timeFormatter = new Intl.DateTimeFormat('zh-CN', {
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  hour12: false,
})

function formatTime(value) {
  if (!value) return '—'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : timeFormatter.format(date)
}

function apiErrorMessage(e, fallback) {
  if (e?.response?.status === 503) {
    return e.response?.data?.message || '「我的记录」暂不可用（数据库未配置）'
  }
  return e?.response?.data?.message || e?.message || fallback
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const res = await getSearchRecords({
      limit: pageSize,
      offset: (page.value - 1) * pageSize,
    })
    if (res?.success) {
      items.value = res.data?.items || []
      total.value = res.data?.total || 0
    } else {
      error.value = res?.message || '加载我的记录失败'
    }
  } catch (e) {
    error.value = '加载我的记录失败：' + apiErrorMessage(e, '网络异常')
  } finally {
    loading.value = false
  }
}

function onPageChange(next) {
  page.value = next
  load()
}

async function openDetail(row) {
  detailVisible.value = true
  detailLoading.value = true
  detail.value = null
  try {
    const res = await getSearchRecord(row.id)
    if (res?.success) {
      detail.value = res.data
    } else {
      ElMessage.error(res?.message || '加载记录详情失败')
      detailVisible.value = false
    }
  } catch (e) {
    ElMessage.error('加载记录详情失败：' + apiErrorMessage(e, '网络异常'))
    detailVisible.value = false
  } finally {
    detailLoading.value = false
  }
}

async function removeRecord(row) {
  try {
    await ElMessageBox.confirm(
      `确定删除「${row.theme}」这条记录吗？删除后不可恢复。`,
      '删除记录',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' }
    )
  } catch {
    return
  }

  try {
    const res = await deleteSearchRecord(row.id)
    if (!res?.success) {
      ElMessage.error(res?.message || '删除失败')
      return
    }
    ElMessage.success('已删除')
    if (items.value.length === 1 && page.value > 1) {
      page.value -= 1
    }
    await load()
  } catch (e) {
    ElMessage.error('删除失败：' + apiErrorMessage(e, '网络异常'))
  }
}

function onRecordsChanged() {
  // 生成流程保存了新记录：如果正停留在本页，自动刷新
  load()
}

onMounted(() => {
  load()
  window.addEventListener('records:changed', onRecordsChanged)
})

onBeforeUnmount(() => {
  window.removeEventListener('records:changed', onRecordsChanged)
})
</script>

<style scoped>
.records-page {
  min-height: calc(100vh - 104px);
}

.records-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.records-title {
  font-size: 16px;
  font-weight: 600;
  color: #303133;
}

.records-sub {
  margin-top: 4px;
  font-size: 12px;
  color: #909399;
}

.records-alert {
  margin-bottom: 12px;
}

.records-table {
  width: 100%;
}

.danger-text {
  color: #f56c6c;
  font-weight: 600;
}

.records-pager {
  display: flex;
  justify-content: flex-end;
  margin-top: 16px;
}

.detail-wrap {
  min-height: 240px;
}

.detail-meta {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 10px;
  font-size: 13px;
  color: #909399;
}

.detail-desc {
  margin-bottom: 12px;
  padding: 10px 12px;
  border-radius: 8px;
  background: #f5f7fa;
  color: #606266;
  font-size: 13px;
  line-height: 1.7;
  white-space: pre-wrap;
}

.detail-error {
  margin-bottom: 12px;
}
</style>
