<script setup>
import { ref, onMounted, computed } from 'vue'
import {
  ChartColumn, Users, UserCheck, Ticket, Folder, Settings, File, HardDrive,
  Trash2, Ban, CircleCheck, Pencil, ChevronLeft, ChevronRight,
  CircleAlert, Info, LoaderCircle, KeyRound, ShieldCheck,
  ShieldPlus, ShieldMinus, Eye, Download, Server, LogOut,
} from '@lucide/vue'
import api from '../api'
import { useAdminStore, useUserStore, useFilesStore } from '../stores'
import AdminInvitesTab from '../components/AdminInvitesTab.vue'
import UserContentDialog from '../components/UserContentDialog.vue'
import { PAGE_SIZE } from '../stores/admin'
import { formatDateTime, formatSize, formatDownloadProgress, bytesToMB, mbToBytes } from '../utils/format'
import { clock } from '../utils/accessCode'
import toast from '../utils/toast'
import { confirmDialog, promptDialog } from '../utils/dialog'

// 访问权限由路由守卫（meta.requiresAdmin）拦截，后端接口再做最终校验
const adminStore = useAdminStore()
const userStore = useUserStore()

const TABS = [
  { key: 'stats', label: '概览', icon: ChartColumn },
  { key: 'users', label: '用户', icon: Users },
  { key: 'invites', label: '邀请码', icon: Ticket },
  { key: 'files', label: '文件', icon: Folder },
  { key: 'settings', label: '设置', icon: Settings },
  { key: 'system', label: '系统信息', icon: Server },
]
const activeTab = ref('stats')

onMounted(async () => {
  // 并行加载，互不影响：任何一个失败都不会阻断其余数据的显示
  // 文件元数据 admin 及以上均可查看（后端 /api/admin/files 同此权限，只返回元数据）；超管的下载按钮走 /api/files/{id}/download
  const tasks = [
    ['统计', adminStore.fetchStats()],
    ['用户', adminStore.fetchUsers()],
    ['邀请码', adminStore.fetchInviteBatches()],
    ['文件', adminStore.fetchFiles()],
    ['设置', adminStore.fetchSettings()],
    ['系统信息', adminStore.fetchDeployInfo()],
  ]
  const results = await Promise.allSettled(tasks.map(([, p]) => p))
  syncSettingsForm()

  const failed = tasks.filter((_, i) => results[i].status === 'rejected').map(([name]) => name)
  if (failed.length > 0) {
    toast.error(`部分数据加载失败：${failed.join('、')}`)
  }
})

const stats = computed(() => adminStore.stats || {})
const STAT_CARDS = computed(() => [
  { label: '用户总数', value: stats.value.total_users || 0, icon: Users },
  { label: '活跃用户', value: stats.value.active_users || 0, icon: UserCheck },
  { label: '文件总数', value: stats.value.total_files || 0, icon: File },
  { label: '总存储', value: formatSize(stats.value.total_storage_bytes || 0), icon: HardDrive },
  { label: '访问码总数', value: stats.value.total_access_codes || 0, icon: KeyRound },
  { label: '有效访问码', value: stats.value.active_access_codes || 0, icon: ShieldCheck },
])

// 系统设置：后端 GET / PATCH 对 admin 及以上开放；数据库里保存的设置只有下面五项，其余配置在 .env
const settingsForm = ref({
  registration_enabled: true,
  show_github_link: true,
  default_quota_mb: 100,
  session_timeout_enabled: true,
  session_timeout_minutes: 120,
})
const isSavingSettings = ref(false)

// 超时时长预设（分钟）
const TIMEOUT_PRESETS = [
  { label: '30 分钟', value: 30 },
  { label: '1 小时', value: 60 },
  { label: '2 小时', value: 120 },
  { label: '4 小时', value: 240 },
  { label: '8 小时', value: 480 },
]

const syncSettingsForm = () => {
  const s = adminStore.settings
  if (!s) return
  settingsForm.value = {
    registration_enabled: s.registration_enabled,
    show_github_link: s.show_github_link,
    default_quota_mb: bytesToMB(s.default_quota_bytes),
    session_timeout_enabled: s.session_timeout_enabled,
    session_timeout_minutes: s.session_timeout_minutes,
  }
}

const handleSaveSettings = async () => {
  // 设置没加载成功时，表单里是初始默认值而不是真实设置，此时保存会把真实设置改成默认值
  if (!adminStore.settings) {
    toast.error('当前设置未能加载，请刷新页面后再保存')
    return
  }
  // 输入框清空后得到的是空字符串，Number('') 等于 0，必须先拦下，否则会静默保存成 0 MB
  const rawQuota = settingsForm.value.default_quota_mb
  const quotaMB = Number(rawQuota)
  if (rawQuota === '' || rawQuota === null || !Number.isInteger(quotaMB) || quotaMB < 0) {
    toast.error('默认配额必须是非负整数（MB）')
    return
  }
  const rawTimeout = settingsForm.value.session_timeout_minutes
  const timeoutMinutes = Number(rawTimeout)
  if (settingsForm.value.session_timeout_enabled) {
    if (rawTimeout === '' || rawTimeout === null || !Number.isInteger(timeoutMinutes) || timeoutMinutes < 1 || timeoutMinutes > 20160) {
      toast.error('超时时长必须是 1–20160 之间的整数（分钟）')
      return
    }
  }
  const payload = {
    registration_enabled: settingsForm.value.registration_enabled,
    show_github_link: settingsForm.value.show_github_link,
    default_quota_bytes: mbToBytes(quotaMB),
    session_timeout_enabled: settingsForm.value.session_timeout_enabled,
  }
  // 超时关闭时不提交时长：输入框可能已被清空，提交了会被后端拒绝；库里原有的时长保留，重新开启时沿用
  if (settingsForm.value.session_timeout_enabled) payload.session_timeout_minutes = timeoutMinutes
  try {
    isSavingSettings.value = true
    await adminStore.updateSettings(payload)
    syncSettingsForm()
    // 侧栏的 GitHub 链接开关与超时时长随 /auth/me 下发：重取一次，改完立刻在本页生效（失败不影响保存结果）
    userStore.fetchUserInfo().catch(() => {})
    toast.success('系统设置已保存')
  } catch (error) {
    toast.error('保存失败：' + error.message)
  } finally {
    isSavingSettings.value = false
  }
}

// 用户行的按钮按角色显示（与后端校验一致，后端是最终防线）：
// admin 只能管理普通用户；superadmin 可改所有人的配额，可启用/禁用、删除、改角色的对象不含 superadmin
const canEditQuota = (user) => userStore.isSuperAdmin || user.role === 'user'
const canToggleStatus = (user) => user.role === 'user' || (userStore.isSuperAdmin && user.role === 'admin')
const canDeleteUser = (user) => userStore.isSuperAdmin && user.role !== 'superadmin'
const canChangeRole = (user) => userStore.isSuperAdmin && user.role !== 'superadmin'
// 踢出：与禁用相同的权限范围（不含自己），但不改账号状态，只使现有登录 token 失效
const canKick = (user) => user.id !== userStore.userInfo?.id && canToggleStatus(user)
// 查看他人文本内容：仅超管，自己的内容在各自页面看
const canViewContent = (user) => userStore.isSuperAdmin && user.id !== userStore.userInfo?.id

const handleToggleUserStatus = async (user) => {
  // 禁用会立即断开该用户的连接，先确认；启用直接执行
  if (user.is_active) {
    const ok = await confirmDialog({
      title: `禁用用户「${user.username}」？`,
      message: '禁用后该用户无法登录，已打开的页面会立即断开。数据会保留，之后可以重新启用。',
      confirmText: '禁用',
      danger: true,
    })
    if (!ok) return
  }

  try {
    await adminStore.updateUserStatus(user.id, !user.is_active)
  } catch (error) {
    toast.error('操作失败：' + error.message)
  }
}

// 踢出用户：使现有 token 失效并断开连接，账号本身不受影响
const handleKickUser = async (user) => {
  const ok = await confirmDialog({
    title: `踢出用户「${user.username}」？`,
    message: '该用户当前的所有登录会话会立即失效，已打开的页面会断开。账号不会被禁用，重新登录即可恢复。',
    confirmText: '踢出',
    danger: true,
  })
  if (!ok) return

  try {
    await api.admin.users.kick(user.id)
    toast.success(`已踢出「${user.username}」`)
  } catch (error) {
    toast.error('操作失败：' + error.message)
  }
}

const handleUpdateQuota = async (user) => {
  const input = await promptDialog({
    title: `修改「${user.username}」的配额`,
    message: `当前已使用 ${formatSize(user.used_bytes || 0)}。`,
    label: '新配额',
    defaultValue: bytesToMB(user.quota_bytes),
    inputType: 'number',
    suffix: 'MB',
    confirmText: '保存',
  })
  if (input === null || input.trim() === '') return
  // 与系统设置同样的校验：非负整数（MB）
  const quotaMB = Number(input.trim())
  if (!Number.isInteger(quotaMB) || quotaMB < 0) {
    toast.error('配额必须是非负整数（MB）')
    return
  }

  try {
    await adminStore.updateUserQuota(user.id, mbToBytes(quotaMB))
    toast.success('配额已更新')
  } catch (error) {
    toast.error('更新失败：' + error.message)
  }
}

const handleChangeRole = async (user) => {
  const promote = user.role === 'user'
  const ok = await confirmDialog(promote
    ? {
        title: `把「${user.username}」设为管理员？`,
        message: '管理员可以管理普通用户（改配额、启用禁用）、邀请码和系统设置，但看不到任何人的文本和文件内容，也不能删除用户。',
        confirmText: '设为管理员',
      }
    : {
        title: `取消「${user.username}」的管理员身份？`,
        message: '取消后该用户变回普通用户，立即失去管理后台的权限。',
        confirmText: '取消管理员',
        danger: true,
      })
  if (!ok) return

  try {
    await adminStore.updateUserRole(user.id, promote ? 'admin' : 'user')
    toast.success(promote ? '已设为管理员' : '已取消管理员身份')
  } catch (error) {
    toast.error('操作失败：' + error.message)
  }
}

// 超管只读查看某个用户的文本内容
const contentViewUser = ref(null)
const openContentView = (user) => {
  if (!canViewContent(user)) return
  contentViewUser.value = user
}

// 超管下载他人文件：与文件页共用下载逻辑（带进度，同一文件不重复发起）
const filesStore = useFilesStore()
const handleAdminDownload = async (file) => {
  try {
    await filesStore.downloadFile(file)
  } catch (error) {
    toast.error('下载失败：' + (error.message || '未知错误'))
  }
}
const downloadProgressText = (file) => formatDownloadProgress(filesStore.downloads[file.id], '下载')

const handleDeleteUser = async (user) => {
  const ok = await confirmDialog({
    title: `删除用户「${user.username}」？`,
    message: '该用户的文本、历史、文件和访问码会被全部删除，此操作不可撤销。',
    confirmText: '删除用户',
    danger: true,
  })
  if (!ok) return

  try {
    await adminStore.deleteUser(user.id)
    toast.success('用户已删除')
  } catch (error) {
    toast.error('删除失败：' + error.message)
  }
}

const ROLE_LABEL = { superadmin: '超级管理员', admin: '管理员', user: '普通用户' }
const ROLE_CLASS = { superadmin: 'badge-accent', admin: 'badge-accent', user: '' }

// 用户行里的用量条：配额为 0 时按已满处理
const usagePercent = (user) => {
  if (!user.quota_bytes) return user.used_bytes ? 100 : 0
  return Math.min(100, Math.round(((user.used_bytes || 0) / user.quota_bytes) * 100))
}

// 分页：skip 为当前页起点
const pageInfo = (skip, total) => ({
  page: Math.floor(skip / PAGE_SIZE) + 1,
  pages: Math.max(1, Math.ceil(total / PAGE_SIZE)),
  hasPrev: skip > 0,
  hasNext: skip + PAGE_SIZE < total,
})
const usersPage = computed(() => pageInfo(adminStore.usersSkip, adminStore.usersTotal))
const filesPage = computed(() => pageInfo(adminStore.filesSkip, adminStore.filesTotal))

const gotoUsersPage = async (delta) => {
  try {
    await adminStore.fetchUsers(Math.max(0, adminStore.usersSkip + delta * PAGE_SIZE))
  } catch (error) {
    toast.error('加载失败：' + error.message)
  }
}
const gotoFilesPage = async (delta) => {
  try {
    await adminStore.fetchFiles(Math.max(0, adminStore.filesSkip + delta * PAGE_SIZE))
  } catch (error) {
    toast.error('加载失败：' + error.message)
  }
}

const formatDate = (value) => formatDateTime(value, '-', false)

// ========== 系统信息 ==========
// 版本号来自服务器 .env 的 CLIPSYNC_TAG；为空表示没走 Docker 部署（开发环境）
const MAX_DEPLOY_NOTE_CHARS = 200
const deployInfo = computed(() => adminStore.deployInfo)
const versionLabel = (version) => {
  if (!version) return '开发版本'
  if (version === 'latest') return 'latest（最新构建）'
  return version
}
const shortCommit = (sha) => (sha ? sha.slice(0, 12) : '-')

// 已运行时长：复用全站 30 秒响应式时钟累加，不重新请求后端
const uptimeText = computed(() => {
  if (!deployInfo.value) return '-'
  const elapsed = Math.max(0, Math.floor((clock.value - adminStore.deployInfoFetchedAt) / 1000))
  const total = deployInfo.value.uptime_seconds + elapsed
  const days = Math.floor(total / 86400)
  const hours = Math.floor((total % 86400) / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  if (days > 0) return `${days} 天 ${hours} 小时`
  if (hours > 0) return `${hours} 小时 ${minutes} 分钟`
  return minutes > 0 ? `${minutes} 分钟` : '不到 1 分钟'
})
const formatFullDate = (value) => formatDateTime(value, '-', true)

const handleEditDeployNote = async (record) => {
  const input = await promptDialog({
    title: record.note ? '修改部署备注' : '添加部署备注',
    message: `写下这次部署的说明，最多 ${MAX_DEPLOY_NOTE_CHARS} 个字；留空表示清除备注。`,
    label: '备注',
    defaultValue: record.note,
    confirmText: '保存',
  })
  if (input === null) return
  const note = input.trim()
  if ([...note].length > MAX_DEPLOY_NOTE_CHARS) {
    toast.error(`备注最多 ${MAX_DEPLOY_NOTE_CHARS} 个字`)
    return
  }
  if (note === record.note) return
  try {
    await adminStore.updateDeploymentNote(record.id, note)
    toast.success(note ? '备注已保存' : '备注已清除')
  } catch (error) {
    toast.error('保存失败：' + error.message)
  }
}
</script>

<template>
  <div class="page">
    <div class="page-header">
      <div>
        <h1 class="page-title">管理后台</h1>
        <p class="page-subtitle">用户、邀请码与系统设置</p>
      </div>
    </div>

    <div class="tabs" role="tablist">
      <button
        v-for="tab in TABS"
        :key="tab.key"
        class="tab"
        :class="{ active: activeTab === tab.key }"
        role="tab"
        :aria-selected="activeTab === tab.key"
        @click="activeTab = tab.key"
      >
        <component :is="tab.icon" />
        {{ tab.label }}
      </button>
    </div>

    <!-- 概览 -->
    <div v-if="activeTab === 'stats'" class="tab-panel">
      <div class="stat-grid">
        <div v-for="card in STAT_CARDS" :key="card.label" class="stat-card card card-hover">
          <div class="stat-head">
            <span class="stat-label">{{ card.label }}</span>
            <component :is="card.icon" class="stat-icon" />
          </div>
          <div class="stat-value">{{ card.value }}</div>
        </div>
      </div>
    </div>

    <!-- 用户管理 -->
    <div v-if="activeTab === 'users'" class="tab-panel">
      <div class="table-wrap">
        <table class="table">
          <thead>
            <tr>
              <th>用户</th>
              <th>角色</th>
              <th>存储使用</th>
              <th>状态</th>
              <th>注册时间</th>
              <th class="cell-actions"><span class="sr-only">操作</span></th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="user in adminStore.users" :key="user.id">
              <td>
                <span class="user-cell">
                  <span class="avatar" aria-hidden="true">{{ user.username.slice(0, 1).toUpperCase() }}</span>
                  <span class="user-name">{{ user.username }}</span>
                </span>
              </td>
              <td>
                <span class="badge" :class="ROLE_CLASS[user.role]">{{ ROLE_LABEL[user.role] || user.role }}</span>
              </td>
              <td>
                <span class="usage">
                  <span class="usage-text">{{ formatSize(user.used_bytes || 0) }} / {{ formatSize(user.quota_bytes) }}</span>
                  <span class="progress usage-bar">
                    <span
                      class="progress-fill"
                      :class="{ warning: usagePercent(user) >= 80 && usagePercent(user) < 95, danger: usagePercent(user) >= 95 }"
                      :style="{ width: usagePercent(user) + '%' }"
                    ></span>
                  </span>
                </span>
              </td>
              <td>
                <span class="badge badge-dot" :class="user.is_active ? 'badge-success' : 'badge-danger'">
                  {{ user.is_active ? '正常' : '已禁用' }}
                </span>
              </td>
              <td class="cell-muted">{{ formatDate(user.created_at) }}</td>
              <td class="cell-actions">
                <!-- 按钮按权限显示：admin 只能管理普通用户；改角色、删除、查看内容仅超管（后端同样校验） -->
                <span class="row-actions">
                  <button
                    v-if="canViewContent(user)"
                    class="btn-icon"
                    title="查看文本内容"
                    aria-label="查看文本内容"
                    @click="openContentView(user)"
                  >
                    <Eye />
                  </button>
                  <button
                    v-if="canEditQuota(user)"
                    class="btn-icon"
                    title="修改配额"
                    aria-label="修改配额"
                    @click="handleUpdateQuota(user)"
                  >
                    <Pencil />
                  </button>
                  <button
                    v-if="canChangeRole(user)"
                    class="btn-icon"
                    :title="user.role === 'user' ? '设为管理员' : '取消管理员'"
                    :aria-label="user.role === 'user' ? '设为管理员' : '取消管理员'"
                    @click="handleChangeRole(user)"
                  >
                    <ShieldPlus v-if="user.role === 'user'" />
                    <ShieldMinus v-else />
                  </button>
                  <button
                    v-if="canKick(user)"
                    class="btn-icon"
                    title="踢出"
                    aria-label="踢出"
                    @click="handleKickUser(user)"
                  >
                    <LogOut />
                  </button>
                  <button
                    v-if="canToggleStatus(user)"
                    class="btn-icon"
                    :title="user.is_active ? '禁用' : '启用'"
                    :aria-label="user.is_active ? '禁用' : '启用'"
                    @click="handleToggleUserStatus(user)"
                  >
                    <Ban v-if="user.is_active" />
                    <CircleCheck v-else />
                  </button>
                  <button
                    v-if="canDeleteUser(user)"
                    class="btn-icon danger"
                    title="删除"
                    aria-label="删除"
                    @click="handleDeleteUser(user)"
                  >
                    <Trash2 />
                  </button>
                </span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-if="usersPage.pages > 1" class="pagination">
        <span>第 {{ usersPage.page }} / {{ usersPage.pages }} 页，共 {{ adminStore.usersTotal }} 个用户</span>
        <span class="pagination-buttons">
          <button class="btn btn-secondary btn-sm" :disabled="!usersPage.hasPrev" @click="gotoUsersPage(-1)">
            <ChevronLeft :size="14" />上一页
          </button>
          <button class="btn btn-secondary btn-sm" :disabled="!usersPage.hasNext" @click="gotoUsersPage(1)">
            下一页<ChevronRight :size="14" />
          </button>
        </span>
      </div>
    </div>

    <!-- 邀请码管理 -->
    <AdminInvitesTab v-if="activeTab === 'invites'" />

    <!-- 文件元数据（admin 及以上）；安全红线：下载按钮只给超管，下载走 /api/files/{id}/download，后端只放行属主与超管 -->
    <div v-if="activeTab === 'files'" class="tab-panel">
      <div class="alert alert-info panel-note">
        <Info />
        <span v-if="userStore.isSuperAdmin">超级管理员可以下载任何用户的文件，每次下载都会记入服务器日志。</span>
        <span v-else>这里只显示文件的元数据，管理员无法查看或下载其他用户的文件内容。</span>
      </div>
      <div v-if="adminStore.files.length === 0" class="empty">
        <span class="empty-icon"><Folder :size="20" /></span>
        <p class="empty-title">还没有文件</p>
        <p class="empty-text">用户上传的文件会在这里列出</p>
      </div>
      <div v-else class="table-wrap">
        <table class="table">
          <thead>
            <tr>
              <th>文件名</th>
              <th>大小</th>
              <th>所属用户</th>
              <th>上传时间</th>
              <th v-if="userStore.isSuperAdmin" class="cell-actions"><span class="sr-only">操作</span></th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="file in adminStore.files" :key="file.id">
              <td><span class="file-name" :title="file.original_name">{{ file.original_name }}</span></td>
              <td class="cell-muted num">{{ formatSize(file.size) }}</td>
              <td>{{ file.username }}</td>
              <td class="cell-muted">{{ formatDate(file.created_at) }}</td>
              <td v-if="userStore.isSuperAdmin" class="cell-actions">
                <button
                  class="btn-icon"
                  :title="downloadProgressText(file)"
                  :aria-label="downloadProgressText(file)"
                  :disabled="!!filesStore.downloads[file.id]"
                  @click="handleAdminDownload(file)"
                >
                  <LoaderCircle v-if="filesStore.downloads[file.id]" class="spin" />
                  <Download v-else />
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-if="filesPage.pages > 1" class="pagination">
        <span>第 {{ filesPage.page }} / {{ filesPage.pages }} 页，共 {{ adminStore.filesTotal }} 个文件</span>
        <span class="pagination-buttons">
          <button class="btn btn-secondary btn-sm" :disabled="!filesPage.hasPrev" @click="gotoFilesPage(-1)">
            <ChevronLeft :size="14" />上一页
          </button>
          <button class="btn btn-secondary btn-sm" :disabled="!filesPage.hasNext" @click="gotoFilesPage(1)">
            下一页<ChevronRight :size="14" />
          </button>
        </span>
      </div>
    </div>

    <!-- 系统设置（admin 与 superadmin 均可修改） -->
    <div v-if="activeTab === 'settings'" class="tab-panel">
      <form class="settings card" @submit.prevent="handleSaveSettings">
        <div v-if="!adminStore.settings" class="alert alert-warning">
          <CircleAlert />
          <span>当前设置未能加载，下面显示的不是真实设置，无法保存。请刷新页面重试。</span>
        </div>

        <div class="setting-row">
          <div class="setting-text">
            <span class="setting-title">开放注册</span>
            <span class="setting-desc">关闭后即使持有有效邀请码也无法注册</span>
          </div>
          <label class="switch">
            <input
              v-model="settingsForm.registration_enabled"
              type="checkbox"
              aria-label="开放注册"
            />
            <span class="switch-track"></span>
          </label>
        </div>

        <div class="setting-row">
          <div class="setting-text">
            <span class="setting-title">显示 GitHub 链接</span>
            <span class="setting-desc">登录后在侧栏底部显示一行小字链接，指向本项目的 GitHub 主页；用户刷新页面或重新登录后生效</span>
          </div>
          <label class="switch">
            <input
              v-model="settingsForm.show_github_link"
              type="checkbox"
              aria-label="显示 GitHub 链接"
            />
            <span class="switch-track"></span>
          </label>
        </div>

        <div class="setting-row">
          <div class="setting-text">
            <label class="setting-title" for="default-quota">新用户默认配额</label>
            <span class="setting-desc">只影响之后注册的用户；已有用户的配额在「用户」页单独修改</span>
          </div>
          <span class="input-with-suffix quota-input">
            <input
              id="default-quota"
              v-model.number="settingsForm.default_quota_mb"
              class="input"
              type="number"
              min="0"
            />
            <span class="input-suffix">MB</span>
          </span>
        </div>

        <div class="setting-row">
          <div class="setting-text">
            <span class="setting-title">会话超时自动退出</span>
            <span class="setting-desc">开启后，长时间不操作会自动退出登录；正在操作的用户在到期前自动续期，不会被频繁打断</span>
          </div>
          <label class="switch">
            <input
              v-model="settingsForm.session_timeout_enabled"
              type="checkbox"
              aria-label="会话超时自动退出"
            />
            <span class="switch-track"></span>
          </label>
        </div>

        <div class="setting-row" v-if="settingsForm.session_timeout_enabled">
          <div class="setting-text">
            <label class="setting-title" for="session-timeout">超时时长</label>
            <span class="setting-desc">从最后一次操作开始计时的空闲时长；已打开的页面最迟在刷新或重新登录后按新时长计算</span>
          </div>
          <span class="input-with-suffix quota-input">
            <input
              id="session-timeout"
              v-model.number="settingsForm.session_timeout_minutes"
              class="input"
              type="number"
              min="1"
              max="20160"
            />
            <span class="input-suffix">分钟</span>
          </span>
        </div>

        <div class="expiry-presets" v-if="settingsForm.session_timeout_enabled" role="group" aria-label="快捷设置超时时长">
          <button
            v-for="preset in TIMEOUT_PRESETS"
            :key="preset.value"
            type="button"
            class="filter-chip preset-chip"
            :class="{ active: Number(settingsForm.session_timeout_minutes) === preset.value }"
            @click="settingsForm.session_timeout_minutes = preset.value"
          >
            {{ preset.label }}
          </button>
        </div>

        <p class="settings-note">
          单文件上限、分片大小、历史保留条数等在服务器的 .env 配置文件里设置，修改后需重启后端生效，不在此修改。
        </p>

        <div class="settings-footer">
          <button
            type="submit"
            class="btn btn-primary"
            :disabled="isSavingSettings || !adminStore.settings"
          >
            <LoaderCircle v-if="isSavingSettings" class="spin" />
            {{ isSavingSettings ? '保存中…' : '保存设置' }}
          </button>
        </div>
      </form>
    </div>

    <!-- 系统信息：admin 及以上可看，只有超管能写部署备注 -->
    <div v-if="activeTab === 'system'" class="tab-panel">
      <div v-if="!deployInfo" class="alert alert-warning">
        <CircleAlert />
        <span>系统信息未能加载，请刷新页面重试。</span>
      </div>
      <template v-else>
        <div class="settings card system-info">
          <div class="setting-row">
            <span class="setting-title">版本</span>
            <span class="system-value">{{ versionLabel(deployInfo.app_version) }}</span>
          </div>
          <div class="setting-row">
            <span class="setting-title">提交号</span>
            <span class="system-value mono">{{ shortCommit(deployInfo.commit_sha) }}</span>
          </div>
          <div class="setting-row">
            <span class="setting-title">分支</span>
            <span class="system-value">{{ deployInfo.branch || '-' }}</span>
          </div>
          <div class="setting-row">
            <span class="setting-title">构建时间</span>
            <span class="system-value">{{ formatFullDate(deployInfo.built_at) }}</span>
          </div>
          <div class="setting-row">
            <span class="setting-title">部署时间</span>
            <span class="system-value">{{ formatFullDate(deployInfo.current?.deployed_at) }}</span>
          </div>
          <div class="setting-row">
            <span class="setting-title">本次启动</span>
            <span class="system-value">{{ formatFullDate(deployInfo.started_at) }}</span>
          </div>
          <div class="setting-row">
            <span class="setting-title">已运行</span>
            <span class="system-value">{{ uptimeText }}</span>
          </div>
          <p class="settings-note">
            版本取自服务器 .env 的 CLIPSYNC_TAG；提交号、分支与构建时间在打包时写入镜像。
            部署时间是这个版本第一次启动的时间，重启不会改变；本次启动时间每次重启都会更新。
          </p>
        </div>

        <h2 class="system-heading">部署记录</h2>
        <div v-if="deployInfo.history.length === 0" class="empty">
          <span class="empty-icon"><Server :size="20" /></span>
          <p class="empty-title">还没有部署记录</p>
          <p class="empty-text">后端每次以新版本启动时会自动记一条</p>
        </div>
        <div v-else class="table-wrap">
          <table class="table">
            <thead>
              <tr>
                <th>版本</th>
                <th>提交号</th>
                <th>部署时间</th>
                <th>备注</th>
                <th v-if="userStore.isSuperAdmin" class="cell-actions"><span class="sr-only">操作</span></th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="record in deployInfo.history" :key="record.id">
                <td>
                  {{ versionLabel(record.app_version) }}
                  <span v-if="deployInfo.current?.id === record.id" class="badge badge-success">当前</span>
                </td>
                <td class="cell-muted mono" :title="record.branch">{{ shortCommit(record.commit_sha) }}</td>
                <td class="cell-muted">{{ formatFullDate(record.deployed_at) }}</td>
                <td>
                  <span v-if="record.note" class="batch-note">{{ record.note }}</span>
                  <span v-else class="batch-note-empty">无备注</span>
                </td>
                <td v-if="userStore.isSuperAdmin" class="cell-actions">
                  <button
                    class="btn-icon"
                    :title="record.note ? '修改备注' : '添加备注'"
                    :aria-label="record.note ? '修改备注' : '添加备注'"
                    @click="handleEditDeployNote(record)"
                  >
                    <Pencil />
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-if="deployInfo.total > deployInfo.history.length" class="settings-note">
          共 {{ deployInfo.total }} 条记录，这里显示最近 {{ deployInfo.history.length }} 条。
        </p>
      </template>
    </div>

    <!-- 超管只读查看用户文本内容 -->
    <UserContentDialog v-if="contentViewUser" :user="contentViewUser" @close="contentViewUser = null" />
  </div>
</template>

<style scoped>
.stat-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: var(--space-4);
}

.stat-card {
  padding: var(--space-5);
}

.stat-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.stat-label {
  font-size: var(--text-sm);
  font-weight: 500;
  color: var(--color-text-secondary);
}

.stat-icon {
  color: var(--color-text-tertiary);
}

.stat-value {
  margin-top: var(--space-3);
  font-size: var(--text-3xl);
  font-weight: 600;
  letter-spacing: -0.02em;
  line-height: 1.1;
  color: var(--color-text);
  font-variant-numeric: tabular-nums;
}

.user-cell {
  display: inline-flex;
  align-items: center;
  gap: 10px;
}

.avatar {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  width: 26px;
  height: 26px;
  border-radius: 50%;
  background: var(--color-bg-muted);
  color: var(--color-text-secondary);
  font-size: var(--text-xs);
  font-weight: 600;
}

.user-name {
  font-weight: 500;
}

.usage {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 140px;
}

.usage-text {
  font-size: var(--text-xs);
  color: var(--color-text-secondary);
  font-variant-numeric: tabular-nums;
}

.usage-bar {
  height: 4px;
}

.row-actions {
  display: inline-flex;
  align-items: center;
  gap: var(--space-1);
}

.filter-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 30px;
  padding: 0 var(--space-3);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-full);
  background: var(--color-bg);
  font-size: var(--text-sm);
  color: var(--color-text-secondary);
  transition: color var(--duration) var(--ease), border-color var(--duration) var(--ease),
    background-color var(--duration) var(--ease);
}

.filter-chip:hover {
  color: var(--color-text);
  border-color: var(--color-border-strong);
}

.filter-chip.active {
  border-color: var(--color-accent);
  background: var(--color-accent-subtle);
  color: var(--color-accent);
}

.batch-note {
  font-weight: 500;
  color: var(--color-text);
  overflow-wrap: anywhere;
}

.batch-note-empty {
  font-weight: 400;
  color: var(--color-text-tertiary);
}

.expiry-presets {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-2);
}

.preset-chip {
  height: 28px;
  font-size: var(--text-xs);
}

.file-name {
  display: inline-block;
  max-width: 360px;
  overflow: hidden;
  text-overflow: ellipsis;
  vertical-align: bottom;
}

.num {
  font-variant-numeric: tabular-nums;
}

.panel-note {
  margin-bottom: var(--space-4);
}

.pagination {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-4);
  margin-top: var(--space-4);
  font-size: var(--text-sm);
  color: var(--color-text-secondary);
}

.pagination-buttons {
  display: inline-flex;
  gap: var(--space-2);
}

.settings {
  max-width: 640px;
  display: flex;
  flex-direction: column;
  padding: var(--space-2) var(--space-6);
}

.settings > .alert {
  margin-top: var(--space-4);
}

.setting-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-6);
  padding: var(--space-5) 0;
  border-bottom: 1px solid var(--color-border);
}

.setting-text {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.setting-title {
  font-size: var(--text-base);
  font-weight: 500;
  color: var(--color-text);
}

.setting-desc {
  font-size: var(--text-sm);
  color: var(--color-text-secondary);
}

.quota-input {
  flex-shrink: 0;
  width: 140px;
}

.settings-note {
  padding: var(--space-4) 0;
  font-size: var(--text-xs);
  color: var(--color-text-tertiary);
}

.settings-footer {
  display: flex;
  justify-content: flex-end;
  margin: 0 calc(-1 * var(--space-6));
  padding: var(--space-4) var(--space-6);
  border-top: 1px solid var(--color-border);
  background: var(--color-bg-subtle);
  border-radius: 0 0 var(--radius-lg) var(--radius-lg);
}

.settings:has(.settings-footer) {
  padding-bottom: 0;
}

.system-info .setting-row {
  padding: var(--space-3) 0;
}

.system-value {
  font-size: var(--text-sm);
  color: var(--color-text);
  text-align: right;
  overflow-wrap: anywhere;
}

.system-heading {
  margin: var(--space-6) 0 var(--space-3);
  font-size: var(--text-base);
  font-weight: 600;
  color: var(--color-text);
}

@media (max-width: 1024px) {
  .stat-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 768px) {
  .stat-value {
    font-size: var(--text-2xl);
  }

  .setting-row {
    flex-direction: column;
    align-items: flex-start;
    gap: var(--space-3);
  }

  .pagination {
    flex-direction: column;
    align-items: flex-start;
  }
}
</style>
